#!/bin/sh
set -eu
cd "$(dirname "$0")"
for candidate in .venv/bin/python python3 python; do
    if "$candidate" run.py --check-market-python 2>/dev/null; then
        exec "$candidate" run.py dashboard --open
    fi
done
if command -v uv >/dev/null 2>&1; then
    exec uv run --locked --extra market --python 3.12 python run.py dashboard --open
fi
case "$(uname -s)/$(uname -m)" in
    Darwin/arm64) target=aarch64-apple-darwin; hash=8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6 ;;
    Darwin/x86_64) target=x86_64-apple-darwin; hash=922b460202707dd5f4ccacbadbe7f6a546cc46e82a99bf50ca99a7977a78eddd ;;
    Linux/aarch64) target=aarch64-unknown-linux-gnu; hash=befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e ;;
    Linux/x86_64) target=x86_64-unknown-linux-gnu; hash=6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0 ;;
    *) echo "请先安装 Python 3.10 或更高版本，再运行启动器。"; exit 1 ;;
esac
dir=".runtime/uv-0.11.26/$target"
tool="$dir/uv-$target/uv"
if [ ! -x "$tool" ]; then
    echo "正在准备本项目的 Python 环境。首次启动需要联网。"
    mkdir -p "$dir"
    archive="$dir/release.tar.gz"
    curl -fL --retry 2 --max-time 180 "https://github.com/astral-sh/uv/releases/download/0.11.26/uv-$target.tar.gz" -o "$archive"
    if command -v shasum >/dev/null 2>&1; then
        printf '%s  %s\n' "$hash" "$archive" | shasum -a 256 -c -
    else
        printf '%s  %s\n' "$hash" "$archive" | sha256sum -c -
    fi
    tar -xzf "$archive" -C "$dir" "uv-$target/uv"
    rm -f "$archive"
fi
exec "$tool" run --locked --extra market --python 3.12 python run.py dashboard --open
