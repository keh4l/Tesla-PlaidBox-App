#!/bin/sh
# 通过反向隧道连车机 root shell（隧道把车机 sshd:2222 映射到本机 127.0.0.1:2200）
cd "$(dirname "$0")" || exit 1
# 私钥在本机 app 私有目录（sshkey.py 生成，不在仓库里）
KEY="$HOME/Library/Application Support/TeslaRootSSH/ssh/id_tesla"
[ -f "$KEY" ] || python3 sshkey.py >/dev/null
echo "[*] 连接 root@127.0.0.1:2200 ..."
exec ssh -i "$KEY" -p 2200 \
    -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null \
    -o ConnectTimeout=6 \
    root@127.0.0.1
