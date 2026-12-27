#!/usr/bin/env bash
# rota-verify: print the sandbox toolchain and run a tiny smoke build for each stack.
set -u
cd /workspace/project || exit 1
mkdir -p proof || { echo "proof/: /workspace/project is not writable by $(id -u); set SANDBOX_UID=$(stat -c %u .) in .env or chown the folder"; exit 1; }
echo "== toolchain =="
python3 --version
node --version 2>/dev/null || echo "node: missing"
g++ --version | head -1
cmake --version | head -1
ffmpeg -version | head -1
command -v blender >/dev/null && blender --version | head -1 || echo "blender: not installed (build with WITH_BLENDER=1)"
python3 -c "import playwright; print('playwright: ok')" 2>/dev/null || echo "playwright: not installed"

echo "== c++ smoke =="
printf '#include <iostream>\nint main(){std::cout << "rota cpp ok\\n";}\n' > /tmp/rota_smoke.cpp
g++ -O2 -o /tmp/rota_smoke /tmp/rota_smoke.cpp && /tmp/rota_smoke

echo "== ffmpeg smoke =="
ffmpeg -y -loglevel error -f lavfi -i testsrc=size=320x240:rate=24 -t 1 -pix_fmt yuv420p proof/smoke.mp4 \
  && ffprobe -v error -show_entries format=duration -of csv=p=0 proof/smoke.mp4

echo "== chromium smoke =="
python3 - <<'PY' || echo "chromium smoke skipped"
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    raise SystemExit("playwright not installed")
with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-gl=swiftshader"])
    pg = b.new_page(viewport={"width": 640, "height": 360})
    pg.set_content("<body style='margin:0;background:#123'><canvas id=c width=640 height=360></canvas>"
                   "<script>const g=document.getElementById('c').getContext('webgl');"
                   "g.clearColor(0.1,0.6,0.9,1);g.clear(g.COLOR_BUFFER_BIT);"
                   "document.title='webgl:'+(g?'ok':'none')</script>")
    print(pg.title())
    pg.screenshot(path="proof/smoke_webgl.png")
    b.close()
PY
ls -la proof
