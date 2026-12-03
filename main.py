import errno
import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

import aiofiles
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from starlette.datastructures import UploadFile


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
COOKIE = "homedrop_session"
SESSION_SECONDS = 7 * 24 * 60 * 60
LOCK_SECONDS = 15 * 60
MAX_FAILURES = 5
CHUNK_SIZE = 1024 * 1024
TEMP_PREFIX = ".homedrop-upload-"
DEFAULT_PASSWORD = "admin123"
LOGGER = logging.getLogger("uvicorn.error")


def load_config():
    config = {
        "host": "0.0.0.0",
        "port": 8765,
        "share_dir": "./shared",
        "password": DEFAULT_PASSWORD,
        "secret_key": "",
    }
    if CONFIG_PATH.exists():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("config.json must contain an object")
        config.update(data)
    for key in ("host", "share_dir", "password", "secret_key"):
        if not isinstance(config[key], str) or (key != "secret_key" and not config[key].strip()):
            raise ValueError(f"Invalid config.json field: {key}")
    if type(config["port"]) is not int or not 1 <= config["port"] <= 65535:
        raise ValueError("config.json port must be between 1 and 65535")
    if len(config["password"]) > 512:
        raise ValueError("config.json password must be at most 512 characters")
    return config


CONFIG = load_config()
SHARE_ROOT = (BASE_DIR / CONFIG["share_dir"]).resolve()
if BASE_DIR.is_relative_to(SHARE_ROOT) or SHARE_ROOT.is_relative_to(BASE_DIR / "static"):
    raise ValueError("The shared directory cannot contain application files")
SHARE_ROOT.mkdir(parents=True, exist_ok=True)
SIGNING_KEY = CONFIG["secret_key"].encode("utf-8") if CONFIG["secret_key"].strip() else secrets.token_bytes(32)
sessions: dict[str, int] = {}
attempts: dict[str, tuple[int, float]] = {}


@asynccontextmanager
async def lifespan(_app):
    if CONFIG["password"] in (DEFAULT_PASSWORD, "CHANGE_ME_BEFORE_USE"):
        LOGGER.warning("SECURITY WARNING: 传书 is using a preset password. Change it before remote access.")
    if not CONFIG["secret_key"].strip():
        LOGGER.warning("SECURITY WARNING: secret_key is empty. A temporary random key is in use.")
    if CONFIG["host"] in ("0.0.0.0", "::"):
        LOGGER.warning("SECURITY WARNING: 传书 is listening on all interfaces. Use loopback or the Tailscale IP.")
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def same_origin(request: Request):
    origin = request.headers.get("origin")
    host = request.headers.get("host", "").lower()
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "跨站请求已拒绝。")
    if origin and origin.lower() != f"{request.url.scheme}://{host}":
        raise HTTPException(403, "请从传书页面发起操作。")


def sign(value: str) -> str:
    return hmac.new(SIGNING_KEY, value.encode("utf-8"), hashlib.sha256).hexdigest()


async def require_session(request: Request) -> str:
    token = request.cookies.get(COOKIE, "")
    session_id, separator, signature = token.partition(".")
    expiry = sessions.get(session_id, 0)
    if separator and expiry > time.time() and hmac.compare_digest(sign(session_id).encode("ascii"), signature.encode("utf-8")):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            same_origin(request)
        return session_id
    if expiry and expiry <= time.time():
        sessions.pop(session_id, None)
    raise HTTPException(401, "请先登录。")


async def read_field(request: Request, name: str) -> str:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "请发送 JSON 数据。")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise HTTPException(413, "提交的内容过长。")
        body.extend(chunk)
    try:
        data = json.loads(body)
        value = data.get(name) if isinstance(data, dict) else None
        if isinstance(value, str):
            value.encode("utf-8")
            return value
    except (ValueError, UnicodeError):
        pass
    raise HTTPException(400, "提交的数据格式有误。")


def locked(retry_at: float, now: float):
    raise HTTPException(429, "尝试次数过多，请在 15 分钟后重试。", headers={
        "Retry-After": str(max(1, int(retry_at - now + 0.999))),
    })


@app.get("/", response_class=HTMLResponse)
def homepage():
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(24)
    return HTMLResponse(html.replace("__HOMEDROP_NONCE__", nonce), headers={
        "Content-Security-Policy": "; ".join((
            "default-src 'none'", f"script-src 'nonce-{nonce}'",
            "style-src 'unsafe-inline'", "connect-src 'self'",
            "base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'",
        )),
    })


@app.post("/api/login")
async def login(request: Request, response: Response):
    same_origin(request)
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    failures, retry_at = attempts.get(ip, (0, 0))
    if retry_at > now and failures >= MAX_FAILURES:
        locked(retry_at, now)
    password = await read_field(request, "password")
    now = time.monotonic()
    for key, (_, expires) in list(attempts.items()):
        if expires <= now:
            del attempts[key]
    failures, retry_at = attempts.get(ip, (0, 0))
    if failures >= MAX_FAILURES:
        locked(retry_at, now)
    if not hmac.compare_digest(password.encode("utf-8"), CONFIG["password"].encode("utf-8")):
        failures += 1
        attempts[ip] = (failures, now + LOCK_SECONDS)
        if failures >= MAX_FAILURES:
            locked(now + LOCK_SECONDS, now)
        raise HTTPException(401, "密码不正确。")
    attempts.pop(ip, None)
    clock = time.time()
    for key, expiry in list(sessions.items()):
        if expiry <= clock:
            del sessions[key]
    session_id = secrets.token_urlsafe(32)
    sessions[session_id] = int(clock) + SESSION_SECONDS
    response.set_cookie(COOKIE, f"{session_id}.{sign(session_id)}", max_age=SESSION_SECONDS,
                        httponly=True, secure=request.url.scheme == "https", samesite="lax")
    return {"ok": True}


api = APIRouter(prefix="/api", dependencies=[Depends(require_session)])


@api.post("/logout")
async def logout(request: Request, response: Response, session_id: str = Depends(require_session)):
    sessions.pop(session_id, None)
    response.delete_cookie(COOKIE, httponly=True, secure=request.url.scheme == "https", samesite="lax")
    return {"ok": True}


def valid_name(name: str) -> bool:
    return bool(name) and not (
        name in (".", "..") or name[-1] in " ." or name.casefold().startswith(TEMP_PREFIX)
        or any(c in '<>:"/\\|?*' or ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in name)
        or PureWindowsPath(name).is_reserved()
        or len(name.encode("utf-16-le")) > 510
        or (os.name != "nt" and len(name.encode("utf-8")) > 255)
    )


def safe_resolve(rel_path: str) -> Path:
    parts = rel_path.split("/") if rel_path else []
    candidate = SHARE_ROOT
    try:
        for part in parts:
            if not valid_name(part):
                raise HTTPException(403, "此路径不允许访问。")
            candidate = candidate / part
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                continue
            attributes = getattr(info, "st_file_attributes", 0)
            if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise HTTPException(403, "此路径不允许访问。")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(SHARE_ROOT):
            raise HTTPException(403, "此路径不允许访问。")
        return resolved
    except (OSError, RuntimeError, ValueError) as error:
        if isinstance(error, NotADirectoryError):
            raise HTTPException(404, "找不到此位置。") from error
        raise HTTPException(403, "此路径不允许访问。") from error


def directory_at(path: str) -> Path:
    directory = safe_resolve(path)
    if not directory.is_dir():
        raise HTTPException(404, "找不到文件夹。")
    return directory


def disk_error(error: OSError) -> HTTPException:
    if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or getattr(error, "winerror", None) == 112:
        return HTTPException(507, "磁盘空间不足。")
    if isinstance(error, FileNotFoundError):
        return HTTPException(404, "文件或文件夹已不存在。")
    if isinstance(error, PermissionError):
        return HTTPException(403, "系统拒绝访问，文件可能正在使用。")
    if error.errno == errno.ENAMETOOLONG or getattr(error, "winerror", None) == 206:
        return HTTPException(400, "文件名或完整路径过长。")
    LOGGER.warning("传书 filesystem operation failed (%s)", type(error).__name__)
    return HTTPException(500, "磁盘操作失败，请在家中电脑上检查文件与权限。")


@api.get("/list")
def list_directory(path: str = ""):
    directory = directory_at(path)
    entries = []
    try:
        for entry in directory.iterdir():
            relative = f"{path}/{entry.name}" if path else entry.name
            try:
                info = safe_resolve(relative).stat()
            except (HTTPException, FileNotFoundError, PermissionError):
                continue
            is_directory = stat.S_ISDIR(info.st_mode)
            if not is_directory and not stat.S_ISREG(info.st_mode):
                continue
            entries.append({"name": entry.name, "type": "directory" if is_directory else "file",
                            "size": 0 if is_directory else info.st_size, "modified": info.st_mtime})
    except OSError as error:
        raise disk_error(error) from error
    entries.sort(key=lambda item: (item["type"] != "directory", item["name"].casefold(), item["name"]))
    return {"path": path, "items": entries}


@api.post("/mkdir", status_code=201)
async def mkdir(request: Request, path: str = ""):
    name = await read_field(request, "name")
    if not valid_name(name):
        raise HTTPException(400, "文件夹名称不符合 Windows 命名规则。")
    directory_at(path)
    folder = safe_resolve(f"{path}/{name}" if path else name)
    try:
        folder.mkdir()
    except FileExistsError as error:
        raise HTTPException(409, "这个名称已存在。") from error
    except OSError as error:
        raise disk_error(error) from error
    return {"name": name}


def publish_file(temporary: Path, directory: Path, name: str) -> str:
    original = Path(name)
    for number in range(10001):
        candidate = name
        if number:
            suffix = f"({number}){original.suffix}"
            stem = original.stem
            while stem and not valid_name(stem + suffix):
                stem = stem[:-1]
            candidate = stem + suffix
            if not stem or not valid_name(candidate):
                raise HTTPException(409, "无法为同名文件生成有效名称。")
        destination = directory / candidate
        try:
            if os.name == "nt":
                os.rename(temporary, destination)
            else:
                os.link(temporary, destination)
        except FileExistsError:
            continue
        return candidate
    raise HTTPException(409, "同名文件过多，请重命名后上传。")


async def save_upload(file: UploadFile, directory: Path) -> str:
    temporary = None
    try:
        fd, filename = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=directory)
        temporary = Path(filename)
        os.close(fd)
        async with aiofiles.open(temporary, "wb") as target:
            while chunk := await file.read(CHUNK_SIZE):
                await target.write(chunk)
        return publish_file(temporary, directory, file.filename)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@api.post("/upload", status_code=201)
async def upload(request: Request, path: str = ""):
    directory_at(path)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "请使用 multipart/form-data 上传文件。")
    try:
        async with request.form(max_files=100, max_fields=0) as form:
            files = form.getlist("files")
            if not files or len(files) != len(form.multi_items()):
                raise HTTPException(400, "请选择至少一个文件。")
            if any(not isinstance(file, UploadFile) or not file.filename or not valid_name(file.filename) for file in files):
                raise HTTPException(400, "文件名不符合 Windows 命名规则。")
            directory = directory_at(path)
            saved = []
            for file in files:
                saved.append({"name": await save_upload(file, directory), "size": file.size})
            return {"files": saved}
    except OSError as error:
        raise disk_error(error) from error


@api.get("/download")
def download(path: str):
    target = safe_resolve(path)
    if not target.is_file():
        raise HTTPException(404, "找不到文件。")
    return FileResponse(target, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename=\"download\"; filename*=UTF-8''{quote(target.name, safe='')}",
        "X-Content-Type-Options": "nosniff",
    })


@api.delete("/delete")
def delete(path: str):
    target = safe_resolve(path)
    if target == SHARE_ROOT:
        raise HTTPException(403, "共享根目录不能删除。")
    try:
        mode = target.stat().st_mode
        if stat.S_ISDIR(mode):
            target.rmdir()
        elif stat.S_ISREG(mode):
            target.unlink()
        else:
            raise HTTPException(403, "此文件类型不能删除。")
    except OSError as error:
        if error.errno in (errno.ENOTEMPTY, errno.EEXIST) or getattr(error, "winerror", None) == 145:
            raise HTTPException(409, "只能删除空文件夹。") from error
        raise disk_error(error) from error
    return {"ok": True}


app.include_router(api)


if __name__ == "__main__":
    uvicorn.run(app, host=CONFIG["host"], port=CONFIG["port"], proxy_headers=True, forwarded_allow_ips="127.0.0.1,::1")
