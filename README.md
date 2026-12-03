# 传书

传书是部署在家用电脑上的个人文件收发站。打开浏览器即可把文件传到家里，也可以下载共享目录里的文件。前端是单页 HTML，后端使用 FastAPI，没有数据库或前端构建步骤。

## 在 Windows 上启动

1. 安装 Python 3.10 或更新版本，安装时启用 PATH 或 Python Launcher。
2. 打开 `config.json`。本机试用时先把 `host` 改成 `127.0.0.1`。换掉预置密码 `admin123`，并用下面的命令生成独立的 `secret_key`。如果你从 Git 获取项目，先将 `config.example.json` 复制为 `config.json`。

   ```powershell
   py -3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

3. 双击 `start.bat`。首次启动会创建 `.venv` 并安装依赖，之后直接复用。浏览器打开 `http://127.0.0.1:8765`，使用配置中的密码登录。

也可在 PowerShell 中手动启动。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

| 配置 | 默认值 | 用途 |
| --- | --- | --- |
| `host` | `0.0.0.0` | 监听地址。本机试用用 `127.0.0.1`。直接通过 Tailscale IP 访问时改成家里电脑的 Tailscale IP。 |
| `port` | `8765` | 本地服务端口。 |
| `share_dir` | `./shared` | 可用相对或绝对路径，缺失时自动创建。相对路径以项目文件夹为基准。Windows 示例为 `D:/传书/共享文件`。 |
| `password` | `admin123` | 登录密码。异地使用前换成长且唯一的密码。 |
| `secret_key` | 空 | Cookie 签名密钥。留空会在启动时生成临时随机密钥，同时输出安全警告。 |

## 通过 Tailscale 访问

在家里电脑和访问设备上安装并登录 Tailscale，确保两台设备互相可达。以下两种访问方式选一种，改完配置后重启传书。

- **直接使用 Tailscale IP。** 在家里电脑运行 `tailscale ip -4`，将 `config.json` 中的 `host` 从 `0.0.0.0` 改成查到的 `100.x.y.z` 固定 IP。这可避免将明文 HTTP 服务暴露给本地局域网。从另一台设备打开 `http://100.x.y.z:8765`。如果 Windows 防火墙拦截，由你在家用机上将规则限定到该监听地址、端口和所需访问范围。
- **通过 HTTPS 访问。** 在配置中使用 `"host": "127.0.0.1"`，先启动传书，再在家里电脑的管理员终端运行以下命令。按提示启用 HTTPS，使用命令输出的地址访问。传书在 HTTPS 下为会话 Cookie 加上 `Secure`。 [Tailscale Serve 官方说明](https://tailscale.com/docs/reference/tailscale-cli/serve)

  ```powershell
  tailscale serve --bg http://127.0.0.1:8765
  ```

家里电脑需要保持开机，传书需要运行。共享目录建议仅授予运行传书的 Windows 账号和可信的本机用户写权限。`config.json` 和默认 `shared/` 已列入 `.gitignore`，如果把共享目录放在仓库内的其他路径，也应忽略该路径。

## 可选 · 开机后在后台运行

1. 用 `start.bat` 成功启动一次来安装依赖，然后关闭该次运行。固定传书的存放路径，例如 `D:\传书`。
2. 在家里电脑的 Tailscale 托盘图标中打开 **Preferences → Run unattended**。 [Tailscale 无人值守说明](https://tailscale.com/docs/how-to/run-unattended)
3. 打开 Windows **任务计划程序**，选择 **创建任务**。使用对项目和共享目录有读写权限的 Windows 帐户，选择 **不管用户是否登录都要运行**，让任务在后台会话中运行。
4. 在 **触发器** 中选择 **启动时**。如果传书直接绑定 Tailscale IP，可延迟约 30 秒，让 Tailscale 先建立接口。 [Windows 启动触发器说明](https://learn.microsoft.com/en-us/windows/win32/taskschd/boottrigger)
5. 在 **操作** 中选 **启动程序**。程序填写 `D:\传书\.venv\Scripts\python.exe`，参数填写 `main.py`，起始于填写 `D:\传书`。将示例路径换成你实际解压的位置。
6. 在 **设置** 中取消任务运行时长限制，并启用失败后重试。保存后先手动运行任务确认能打开页面，再重启家里电脑，在登录 Windows 之前从另一台设备测试访问。

## 基础验收

1. 在无痕窗口访问 `/api/list`，预期返回 `401`。登录后刷新页面，预期仍能看到目录。退出后再访问，预期返回 `401`。
2. 新建「验收」文件夹并进入。一次选择几个文件，包含 `中文 文件.txt` 和一个较大的视频或压缩包。查看每个任务的进度，完成后确认列表、文件大小和修改时间。
3. 再上传一次同名文件，预期出现 `中文 文件(1).txt`。下载时检查浏览器采用 `中文 文件.txt`，并用 `Get-FileHash` 比对原始文件和下载件。
4. 返回根目录，尝试删除含文件的「验收」，预期界面提示只能删除空文件夹。删除文件后可以删除这个空文件夹。
5. 登录后访问 `/api/list?path=..%2F`，预期返回 `403`。使用单独浏览器在同一 IP 输入五次错误密码，第五次起返回 `429`，等 `Retry-After` 指示的时长之后再试。
6. 从另一台已联网的设备打开 Tailscale 地址，分别完成一次上传和下载。

## 大文件与会话

- 浏览器为每个文件使用独立的上传请求。进度到 `100%` 后会显示「保存中」，服务端落盘完成后才显示「已上传」。传输中断后可重新选择文件。
- multipart 大文件由框架写入系统临时盘，传书再按 1 MiB 分块写到共享目录所在盘，保存完毕后发布文件。准备足够的临时盘和共享盘空间，两者在同一盘时需要容纳两份数据。单次 API 请求可包含最多 100 个 `files` 字段，已成功保存的文件逐个生效。
- 会话最长 7 天。退出会撤销当前会话。会话和登录失败次数保存在内存中，应用按单进程运行，重启服务后需要重新登录。
- Tailwind 的浏览器脚本固定版本并校验完整性。核心样式内置，CDN 不通时界面仍可使用。[Tailwind Play CDN 文档](https://tailwindcss.com/docs/installation/play-cdn)
