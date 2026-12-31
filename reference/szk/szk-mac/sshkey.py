#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机 SSH 密钥：车机 root 登录用 id_tesla，反向隧道用 id_rev / host_rev_key。

仓库不再携带任何私钥：第一次用到时在本机用 ssh-keygen 生成 ed25519 密钥对，放在
app 私有目录（mac: ~/Library/Application Support/TeslaRootSSH/ssh；
win: %APPDATA%\\TeslaRootSSH\\ssh）。只有公钥会被写进 fixip.sh / ssh_agent.sh 下发。
"""
import json
import os
import subprocess

NAMES = ("id_tesla", "id_rev", "host_rev_key")


def appdata_dir():
    """app 私有目录（mac: ~/Library/Application Support/TeslaRootSSH；win: %APPDATA%\\TeslaRootSSH）。"""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "TeslaRootSSH")
    return os.path.expanduser("~/Library/Application Support/TeslaRootSSH")


def key_dir():
    return os.path.join(appdata_dir(), "ssh")


def _keygen_exe():
    """Windows 自带 OpenSSH 在 System32\\OpenSSH；macOS/Linux 直接用 PATH 里的 ssh-keygen。"""
    if os.name == "nt":
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "OpenSSH", "ssh-keygen.exe")
        if os.path.exists(p):
            return p
    return "ssh-keygen"


def ensure():
    """补齐缺的密钥（已有则不动），返回 ssh 目录。"""
    d = key_dir()
    os.makedirs(d, exist_ok=True)
    for name in NAMES:
        priv = os.path.join(d, name)
        if os.path.exists(priv):
            continue
        subprocess.run([_keygen_exe(), "-q", "-t", "ed25519", "-N", "", "-C", name,
                        "-f", priv], check=True, capture_output=True)
    return d


def path(name):
    """密钥文件绝对路径（name 可带 .pub）。"""
    return os.path.join(key_dir(), name)


def pubkey(name="id_tesla"):
    """公钥一行（ssh-ed25519 AAAA…）。"""
    ensure()
    with open(path(name + ".pub"), encoding="ascii") as f:
        return f.read().strip()


def privkey(name="id_rev"):
    """私钥全文（OpenSSH 格式）。"""
    ensure()
    with open(path(name), encoding="ascii") as f:
        return f.read().strip()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true",
                    help="输出 JSON（供 C# / 其它脚本替换 fixip / ssh_agent 模板里的占位符）")
    a = ap.parse_args()
    d = ensure()
    if a.json:
        print(json.dumps({"dir": d, "id_tesla": path("id_tesla"),
                          "id_tesla_pub": pubkey("id_tesla"),
                          "id_rev_priv": privkey("id_rev")}))
    else:
        print(d)


if __name__ == "__main__":
    main()
