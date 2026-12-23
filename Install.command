#!/bin/bash
# macOS (including the system Bash 3.2) and Linux.
set -eu
umask 077
unset CDPATH BSCHEK_API_TOKEN GH_TOKEN GITHUB_TOKEN
temp_dir=
interactive=0
if [[ $# -eq 0 && -t 0 && -t 1 ]]; then interactive=1; fi

finish() {
    local status=$?
    trap - EXIT
    if [[ -n "$temp_dir" ]]; then rm -rf -- "$temp_dir" || :; fi
    if [[ "$interactive" == 1 ]]; then
        printf '\nНажмите Enter, чтобы закрыть окно… '
        read -r || :
    fi
    exit "$status"
}
trap finish EXIT
trap 'interactive=0; exit 130' INT
trap 'interactive=0; exit 143' TERM
trap 'interactive=0; exit 129' HUP

fail() {
    printf 'Ошибка: %s\n' "$1" >&2
    exit 1
}

case "$#:${1-}" in
    0:|1:--check|1:--update|1:--uninstall|1:--profile) ;;
    *) fail 'Допустим один параметр из списка --check, --update, --uninstall, --profile.' ;;
esac
cd -P -- "$(dirname -- "$0")"
[[ -f bootstrap.py ]] || fail 'Распакуйте архив целиком и повторите установку.'

BSCHEK_UV=$(type -P uv || :)
if [[ -z "$BSCHEK_UV" && -x "$HOME/.local/bin/uv" ]]; then
    BSCHEK_UV="$HOME/.local/bin/uv"
fi
if [[ -z "$BSCHEK_UV" ]]; then
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64|Darwin-aarch64)
            target=aarch64-apple-darwin
            expected=6b71028a6b904f2ae3340ef52e595512de807d06c0a20eaef2f692581b246558 ;;
        Darwin-x86_64)
            target=x86_64-apple-darwin
            expected=a04c2ffeac28b2003a2c13caf538ab425fcd7def3e4a41571f4a8fb370a66af3 ;;
        Linux-arm64|Linux-aarch64)
            target=aarch64-unknown-linux-gnu
            expected=74f2f5c6024d397481db228db8fc25eed420db192243f88438c118e7e013e585 ;;
        Linux-x86_64)
            target=x86_64-unknown-linux-gnu
            expected=5acfd9177cfecf0bf87578f059728215ccc884388988f55f7a65041b57387d91 ;;
        *) fail 'Установите uv для своей системы и повторите запуск.' ;;
    esac
    temp_dir=$(mktemp -d "${TMPDIR:-/tmp}/bschek.XXXXXXXXXX")
    archive="$temp_dir/uv.tar.gz"
    url="https://github.com/astral-sh/uv/releases/download/0.13.8/uv-$target.tar.gz"
    printf 'Загружаю uv 0.13.8…\n'
    if command -v curl >/dev/null; then
        curl -q --proto '=https' --proto-redir '=https' -fsSL --retry 2 -o "$archive" "$url"
    elif command -v wget >/dev/null; then
        wget --no-config --https-only -O "$archive" "$url"
    else
        fail 'Для загрузки uv нужен curl или wget.'
    fi
    if command -v sha256sum >/dev/null; then
        actual=$(sha256sum < "$archive")
    elif command -v shasum >/dev/null; then
        actual=$(shasum -a 256 < "$archive")
    else
        fail 'Для проверки uv нужен sha256sum или shasum.'
    fi
    [[ "${actual%% *}" == "$expected" ]] || fail 'Контрольная сумма SHA-256 архива uv не совпала.'
    tar -xzf "$archive" -C "$temp_dir" "uv-$target/uv"
    BSCHEK_UV="$temp_dir/uv-$target/uv"
fi
if [[ "$BSCHEK_UV" != /* ]]; then BSCHEK_UV="$PWD/$BSCHEK_UV"; fi
export BSCHEK_UV
"$BSCHEK_UV" run --no-project --python 3.13 --no-config --managed-python python -IB bootstrap.py "$@"
