"""联网策略：默认只允许智能体访问中国大陆网段的站点。

为什么需要它：这台机器所在网络访问境外站点会长时间超时（实测维基百科 42 秒才失败）。
与其等超时，不如**先判断再拒绝**，并明确告诉模型「别重试」，省时间也省 token。

判断顺序：
  1. 命中 `web_block_domains`（后缀匹配）→ 直接拒绝
  2. 命中 `web_allow_domains` → 直接放行（用于「国内站点但落在境外 CDN」这类例外）
  3. 本地 / 私有地址 → 放行
  4. 解析域名，看是否有 IP 落在中国大陆网段（列表来自 ispip.clang.cn，缓存在 data/cn_ips_*.txt）
     - 有 → 放行
     - 没有 → 拒绝，并把解析到的 IP 写进理由里

命令行刷新网段清单：python netpolicy.py --refresh
"""
from __future__ import annotations

import ipaddress
import socket
import sys
import time
import urllib.request
from pathlib import Path

import config as cfgmod

V4_URL = "https://ispip.clang.cn/all_cn.txt"
V6_URL = "https://ispip.clang.cn/all_cn_ipv6.txt"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"}

_cache = {"v4": [], "v6": [], "loaded_at": 0.0}

# 只把「真正的本机/内网地址」当自己人。
# 注意：不能用 ipaddress 的 is_private —— IPv6 里 2001::/23（Teredo 等）也算 private，
# 而 DNS 污染正好把被墙域名解析成 2001::1，用它就会误放行。
_LOCAL = [ipaddress.ip_network(x) for x in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "100.64.0.0/10", "::1/128", "fc00::/7", "fe80::/10",
)]
# 隧道/过渡地址：污染常用，绝不能当成国内
_TUNNEL = [ipaddress.ip_network(x) for x in ("2001::/32", "2002::/16", "64:ff9b::/96")]
# 国内域名后缀：注册在中国的域名，直接放行（不受 CDN 落在境外的误伤）
_CN_SUFFIXES = (".cn",)


def _list_path(version: str) -> Path:
    return cfgmod.DATA_DIR / ("cn_ips_%s.txt" % version)


def refresh(force: bool = False) -> str:
    """下载 / 更新中国 IP 段清单，返回说明文字。"""
    cfgmod.DATA_DIR.mkdir(parents=True, exist_ok=True)
    messages = []
    for version, url in (("v4", V4_URL), ("v6", V6_URL)):
        target = _list_path(version)
        if target.exists() and not force:
            age_days = (time.time() - target.stat().st_mtime) / 86400.0
            ttl = float(cfgmod.load_config().get("cn_ip_list_ttl_days", 30))
            if age_days < ttl:
                messages.append("%s 还新鲜（%.1f 天 < %.0f 天），跳过" % (version, age_days, ttl))
                continue
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read(5_000_000)
        except Exception as exc:  # noqa: BLE001
            messages.append("%s 下载失败：%s" % (version, exc))
            continue
        # 只保留合法 CIDR 行，避免脏数据把解析搞崩
        good = []
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                ipaddress.ip_network(line, strict=False)
                good.append(line)
            except ValueError:
                continue
        target.write_text("\n".join(good) + "\n", encoding="utf-8")
        messages.append("%s 已更新：%d 条网段" % (version, len(good)))
    _cache["loaded_at"] = 0.0        # 强制下次重新载入
    return "；".join(messages)


def load(force: bool = False) -> None:
    """把清单读进内存（只做一次，按 ttl 过期可重载）。"""
    ttl = float(cfgmod.load_config().get("cn_ip_list_ttl_days", 30)) * 86400
    if not force and _cache["loaded_at"] and (time.time() - _cache["loaded_at"]) < ttl:
        return
    for version in ("v4", "v6"):
        nets = []
        path = _list_path(version)
        if path.exists():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    nets.append(ipaddress.ip_network(line, strict=False))
                except ValueError:
                    continue
        _cache[version] = nets
    _cache["loaded_at"] = time.time()


def has_data() -> bool:
    load()
    return bool(_cache["v4"] or _cache["v6"])


def ip_is_cn(ip_text: str) -> bool:
    load()
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    for net in _TUNNEL:
        if addr in net:
            return False            # Teredo/6to4 这类不算国内
    for net in _LOCAL:
        if addr in net:
            return True             # 本机/内网
    pool = _cache["v4"] if addr.version == 4 else _cache["v6"]
    for net in pool:
        if addr in net:
            return True
    return False


def _matches(host: str, rules) -> bool:
    host = (host or "").lower().strip(".")
    for rule in rules or ():
        rule = str(rule).lower().strip().strip(".")
        if not rule:
            continue
        if host == rule or host.endswith("." + rule):
            return True
    return False


def check_url(url: str, cfg: dict | None = None):
    """返回 (是否放行, 理由, 解析到的 IP 列表)。"""
    import urllib.parse

    cfg = cfg or cfgmod.load_config()
    parsed = urllib.parse.urlparse(url if "://" in url else "http://" + url)
    host = (parsed.hostname or "").strip()
    if not host:
        return False, "网址里没有主机名：%s" % url, []

    if _matches(host, cfg.get("web_block_domains")):
        return False, "%s 在你的禁止名单（web_block_domains）里" % host, []
    if _matches(host, cfg.get("web_allow_domains")):
        return True, "在允许名单（web_allow_domains）里", []
    if host.lower().endswith(_CN_SUFFIXES):
        return True, ".cn 域名（中国注册）直接放行", []

    # 主机名直接是 IP
    try:
        ipaddress.ip_address(host)
        if ip_is_cn(host):
            return True, "IP 属中国大陆网段", [host]
        return False, "%s 不是中国大陆的 IP" % host, [host]
    except ValueError:
        pass

    if not cfg.get("web_domestic_only", True):
        return True, "只允许国内站点：关闭", []

    if not has_data():
        # 没有网段清单就不拦，但要说明（避免误伤）
        return True, "没有中国网段清单（可运行 python netpolicy.py --refresh 生成）", []

    try:
        # 解析很快；解析不动就直接拒绝，不再等连接超时
        socket.setdefaulttimeout(5)
        infos = socket.getaddrinfo(host, None)
    except Exception as exc:  # noqa: BLE001
        return False, "%s 域名解析失败（%s）" % (host, exc), []
    finally:
        socket.setdefaulttimeout(None)

    ips = []
    for info in infos:
        addr = info[4][0]
        if addr not in ips:
            ips.append(addr)
    if not ips:
        return False, "%s 没有解析到任何地址" % host, []
    for addr in ips:
        if ip_is_cn(addr):
            return True, "解析到中国大陆网段（%s）" % addr, ips
    return False, "%s 解析到 %s，都不是中国大陆网段" % (host, "、".join(ips[:3])), ips


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if "--refresh" in sys.argv or "-r" in sys.argv:
        print(refresh(force=True))
        load(force=True)
        print("已载入：IPv4 %d 条 / IPv6 %d 条" % (len(_cache["v4"]), len(_cache["v6"])))
        return 0
    if "--check" in sys.argv:
        idx = sys.argv.index("--check")
        for url in sys.argv[idx + 1:]:
            allowed, reason, ips = check_url(url)
            print("%-42s %s  %s" % (url, "放行" if allowed else "拒绝", reason))
        return 0
    print(__doc__)
    print("现在载入：IPv4 %d 条 / IPv6 %d 条" % (len(_cache["v4"]), len(_cache["v6"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
