#!/bin/bash
set -e

ln -sfnT /home/frappe/frappe-bench/assets /home/frappe/frappe-bench/sites/assets
exec "$@"
