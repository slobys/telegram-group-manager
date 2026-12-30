"""Real optional image build and offline non-root, read-only runtime check."""
from pathlib import Path
import subprocess
import uuid

ROOT=Path(__file__).resolve().parents[1]


def main():
    tag='groupguard-ai-smoke:'+uuid.uuid4().hex[:12]
    try:
        subprocess.run(['docker','build','--build-arg','WITH_AI_IMAGES=1','--build-arg','WITH_VIDEO=1','--build-arg','WITH_OCR=0','-t',tag,'.'],cwd=ROOT,check=True)
        from smoke_ollama_ssh import smoke
        smoke(tag)
        code="""
import io, os, subprocess, sys
from PIL import Image
from app.ai_guard.images import capabilities, inspect
assert os.getuid()==10001
assert all(capabilities().values()), capabilities()
langs=subprocess.check_output(['tesseract','--list-langs'],text=True)
assert 'chi_sim' in langs and 'eng' in langs
result=inspect(sys.stdin.buffer.read())
assert 'https://promo.example/join' in result['qr'], result['qr']
with Image.open(io.BytesIO(result['jpeg'])) as image:
    assert max(image.size)<=512 and not image.getexif()
print('REAL AI IMAGE CONTAINER OK: QR, OCR languages, sanitized image; non-root/read-only/no network')
import tempfile, time
from app.video_ads import decode
mp4=subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i','color=red:s=640x360:r=5:d=2',
    '-threads','1','-c:v','libx264','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'], timeout=8)
with tempfile.TemporaryFile() as video:
    video.write(mp4)
    pic=decode(video,1,time.monotonic()+5)
    with Image.open(io.BytesIO(pic)) as img:
        assert img.size==(640,360)
print('REAL VIDEO CONTAINER OK: MP4 seek and decode, offline, 1 CPU, 384 MiB')
"""
        subprocess.run(['docker','run','--rm','-i','--read-only','--network','none','--tmpfs','/tmp:size=64m',
                        '--memory','384m','--cpus','1','-e','OMP_THREAD_LIMIT=1',tag,'python','-c',code],
                       input=(ROOT/'tests/fixtures/ai-qr.png').read_bytes(),cwd=ROOT,check=True,timeout=60)
    finally:
        subprocess.run(['docker','image','rm','-f',tag],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)


if __name__=='__main__': main()
