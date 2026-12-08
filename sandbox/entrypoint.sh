#!/usr/bin/env bash
# Starts the APT allow-list proxy (squid) and the LLM token-budget proxy.
set -euo pipefail

: "${RALF_UPSTREAM_URL:?RALF_UPSTREAM_URL must be set}"
APT_ALLOWED_DOMAINS="${APT_ALLOWED_DOMAINS:-archive.ubuntu.com security.ubuntu.com ports.ubuntu.com}"
APT_PROXY_PORT="${APT_PROXY_PORT:-3128}"

# Company CA certificates: same approach as the official Temurin image
# (copy /certificates/* into the system store and run update-ca-certificates).
if [ -d /certificates ] && [ "$(ls -A /certificates 2>/dev/null)" ]; then
  cp -La /certificates/* /usr/local/share/ca-certificates/
  update-ca-certificates
fi

# Domains are matched as suffixes (".archive.ubuntu.com" also covers de.archive.ubuntu.com).
acl_domains=""
for d in $APT_ALLOWED_DOMAINS; do acl_domains+=" .${d#.}"; done

cat > /etc/squid/squid.conf <<CONF
http_port ${APT_PROXY_PORT}
acl apt_mirrors dstdomain${acl_domains}
acl SSL_ports port 443
acl Safe_ports port 80 443
acl CONNECT method CONNECT
http_access deny !Safe_ports
http_access deny CONNECT !SSL_ports
http_access allow apt_mirrors
http_access deny all
cache deny all
access_log /var/log/squid/access.log
cache_log /dev/null
pid_filename /run/squid.pid
logfile_rotate 0
shutdown_lifetime 1 seconds
CONF

echo "[ralf-sandbox] apt allow-list:${acl_domains}"
mkdir -p /var/log/squid && touch /var/log/squid/access.log && chown -R proxy:proxy /var/log/squid
squid -N -f /etc/squid/squid.conf &
tail -qF /var/log/squid/access.log | sed -u 's/^/[apt-proxy] /' &
python3 -u /opt/ralf/ralf_proxy.py &

# If either process dies, take the container down so docker restarts it.
wait -n
exit 1
