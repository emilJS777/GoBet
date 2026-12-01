#!/bin/sh
set -eu

# Named volumes may be mounted root-owned even when the image uses a static user.
mkdir -p /data
chown -R gobet:gobet /data
exec runuser -u gobet -- "$@"
