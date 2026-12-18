"""固定地址的 Tailscale HTTPS 接入，不开启公网 Funnel。"""
import json
import re
from pathlib import Path
import shutil
import subprocess

HTTPS_PORT = 8443
CREATE_NO_WINDOW = 0x08000000


def _permission_result(output):
    text = output.decode("utf-8", "replace") if isinstance(output, bytes) else str(output)
    links = re.findall(r"https://login\.tailscale\.com/[^\s]+", text)
    if links:
        return {"ready": False, "message": "已打开 Tailscale 官方授权页，请启用 HTTPS/Serve 后再次点击。",
                "authorization_url": links[0]}
    return {"ready": False, "message": "连接配置未完成，请检查 Tailscale 网络与 HTTPS 授权后重试。"}


def executable():
    found = shutil.which("tailscale")
    default = Path("C:/Program Files/Tailscale/tailscale.exe")
    return found or (str(default) if default.is_file() else None)


def inspect():
    path = executable()
    if not path:
        return {"ready": False, "message": "先在电脑和手机安装 Tailscale，并登录同一账号。"}
    try:
        result = subprocess.run([path, "status", "--json"], capture_output=True, timeout=8,
                                creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"ready": False, "message": "无法读取 Tailscale 状态，请先启动并登录 Tailscale。"}
    if data.get("BackendState") != "Running":
        return {"ready": False, "message": "请在电脑 Tailscale 中完成登录，并保持连接。"}
    dns = str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not dns.endswith(".ts.net"):
        return {"ready": False, "message": "请在 Tailscale 管理页启用 MagicDNS 与 HTTPS。"}
    return {"ready": True, "message": "私有网络已连接", "url": "https://%s:%s" % (dns, HTTPS_PORT)}


def enable(port):
    status = inspect()
    if not status["ready"]:
        return status
    path = executable()
    target = "http://127.0.0.1:%d" % port
    try:
        result = subprocess.run([path, "serve", "status", "--json"], capture_output=True,
                                timeout=8, creationflags=CREATE_NO_WINDOW)
        if result.returncode != 0:
            return {"ready": False, "message": "无法确认现有 HTTPS 配置，请检查 Tailscale 版本和权限。"}
        config = json.loads(result.stdout or b"{}")
        if (config.get("TCP") or {}).get(str(HTTPS_PORT)) and target not in json.dumps(config):
            return {"ready": False, "message": "HTTPS 8443 端口已用于其他服务，未覆盖原配置。"}
        result = subprocess.run([path, "serve", "--bg", "--yes", "--https=%s" % HTTPS_PORT, target],
                                capture_output=True, timeout=20, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        return _permission_result((exc.stdout or b"") + (exc.stderr or b""))
    except (OSError, ValueError):
        return {"ready": False, "message": "连接配置未完成，请检查 Tailscale 网络与 HTTPS 授权后重试。"}
    if result.returncode != 0:
        return _permission_result(result.stdout + result.stderr)
    return status
