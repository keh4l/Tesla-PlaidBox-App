#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用本机 IP/MAC + 本机密钥填充 fixip.template.sh，生成车机侧 fixip.sh。

密钥不再随仓库 / 发布物分发：首次运行时在本机生成（见 sshkey.py），
这里只把公钥和 id_rev 私钥渲染进下发的脚本。
"""
import os
import sys
from netinfo import pc_ips, pc_mac
import sshkey

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    args = sys.argv[1:]
    sel = []
    if '--nics' in args:
        i = args.index('--nics')
        if i + 1 < len(args):
            sel = args[i + 1].split()
    auto = pc_ips()
    ips = []
    for x in sel + auto:
        if x not in ips:
            ips.append(x)
    mac = pc_mac() or ''
    if not ips:
        sys.exit('[!] 没找到局域网 IPv4，检查网络连接')
    tpl_path = os.path.join(HERE, 'fixip.template.sh')
    tpl = open(tpl_path, encoding='utf-8').read()
    out = (tpl.replace('__PC_IPS__', ' '.join(ips)).replace('__PC_MAC__', mac)
              .replace('__AUTHORIZED_KEY__', sshkey.pubkey('id_tesla'))
              .replace('__ID_REV_PRIV__', sshkey.privkey('id_rev')))
    dst = os.path.join(HERE, 'fixip.sh')
    open(dst, 'w', encoding='utf-8').write(out)
    os.chmod(dst, 0o755)
    print('[+] 已生成 fixip.sh')
    print('    PC_IPS =', ' '.join(ips))
    print('    PC_MAC =', mac)
    print('    ssh 密钥目录 =', sshkey.key_dir())


if __name__ == '__main__':
    main()
