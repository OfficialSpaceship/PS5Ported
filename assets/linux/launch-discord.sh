#!/bin/sh
set -eu
bootstrap=$1
shift
directory="$XDG_CONFIG_HOME/discord"
host="$directory/Discord"
if [ ! -x "$host" ]; then
    mkdir -p "$directory"
    release=$("$bootstrap" "$directory" stable https://updates.discord.com/)
    case "$release" in
        ""|/*|*..*|*\\*) exit 2 ;;
    esac
    host="$directory/$release/Discord"
fi
exec "$host" "$@"
