"""Optional local image inspection; never open URLs embedded in QR codes."""
import hashlib
import io
import re
import shutil
import subprocess
import warnings


def capabilities():
    try:
        from PIL import Image
        pillow=bool(Image)
    except ImportError:
        pillow=False
    return {'pillow':pillow,'qr':bool(shutil.which('zbarimg')),'ocr':bool(shutil.which('tesseract'))}


def inspect(data, *, poster=False, ocr_enabled=True):
    if not isinstance(data,bytes) or not 1<=len(data)<=3_000_000:
        raise ValueError('image_size')
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError('image_tools_unavailable') from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format not in ('JPEG','PNG','WEBP') or original.width*original.height>16_000_000:
                    raise ValueError('image_format_or_dimensions')
                original.load()
                image=ImageOps.exif_transpose(original).convert('RGB')
                size=image.size
                image.thumbnail((1024,1024))
                local=io.BytesIO(); image.save(local,format='PNG')
                gray=image.convert('L').resize((9,8)).tobytes()
                bits=0
                for row in range(8):
                    for col in range(8):
                        bits=(bits<<1)|int(gray[row*9+col]>gray[row*9+col+1])
                preview=image.copy()
                preview.thumbnail((512,512))
                # Keep OCR and local template features at their existing resolution.
                # Bound only the sanitized upload, especially for noisy photos.
                for quality in (80,68,55):
                    output=io.BytesIO()
                    preview.save(output,format='JPEG',quality=quality,optimize=True)
                    if output.tell()<=96*1024:
                        break
                    if quality==68:
                        preview.thumbnail((384,384))
    except (OSError,ValueError,Image.DecompressionBombWarning,Image.DecompressionBombError):
        raise ValueError('invalid_image') from None
    qr=[]
    qr_truncated=False
    qr_failed=False
    if shutil.which('zbarimg'):
        try:
            proc=subprocess.run(['zbarimg','--quiet','--raw','-'],input=local.getvalue(),capture_output=True,timeout=3,check=False)
            if proc.returncode==0:
                codes=[line.strip() for line in proc.stdout[:8192].decode('utf-8','replace').splitlines() if line.strip()]
                qr_truncated=len(proc.stdout)>8192 or len(codes)>8 or any(len(line)>800 for line in codes)
                qr=[line[:800] for line in codes[:8]]
            elif proc.returncode != 4:  # zbar exits with 4 when no symbols are found
                qr_failed=True
        except (OSError,subprocess.TimeoutExpired):
            qr_failed=True
    visual=None
    if poster:
        from ..posters import visual as describe
        visual=describe(image,size,bool(qr))
    ocr=''
    confidence=0
    if ocr_enabled and shutil.which('tesseract'):
        from ..ocr import extract_tesseract
        box=visual.get('box') if visual else None
        if qr and not visual:
            from ..posters import qr_box
            box=qr_box(image)
        if box:
            # Prevent QR noise in OCR. Never change the image used for QR or vision.
            image.paste("white",tuple(round(v*image.size[i%2]) for i,v in enumerate(box)))
            local=io.BytesIO()
            image.save(local,format='PNG')
        ocr,confidence=extract_tesseract(local.getvalue())
        if confidence<50: ocr=''
    return {'image_hash':hashlib.sha256(data).hexdigest(),'perceptual':f'{bits:016x}',
            'jpeg':output.getvalue(),'qr':qr,'ocr':ocr[:1200],'ocr_confidence':confidence,'visual':visual,
            'ocr_truncated':len(ocr)>1200, 'qr_truncated':qr_truncated, 'qr_failed':qr_failed,
            'sensitive_qr':qr_truncated or qr_failed or any(
                re.search(r"(?i)(?:[/?:&](?:login|oauth|sign[-_]?in|payment|checkout|pay)\b|(?:token|secret|password)=)",value)
                or value.lower().startswith(('wifi:','otpauth:','bitcoin:','ethereum:',
                'tg://login','https://t.me/login','https://telegram.me/login','mecard:','begin:vcard',
                'wxp:','weixin:','upi:','https://qr.alipay.com/','https://payapp.weixin.qq.com/')) for value in qr)}
