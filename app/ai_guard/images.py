"""Optional local image inspection; never open URLs embedded in QR codes."""
import hashlib
import io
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


def inspect(data, *, poster=False):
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
                output=io.BytesIO(); preview.save(output,format='JPEG',quality=80)
    except (OSError,ValueError,Image.DecompressionBombWarning,Image.DecompressionBombError):
        raise ValueError('invalid_image') from None
    qr=[]
    if shutil.which('zbarimg'):
        try:
            proc=subprocess.run(['zbarimg','--quiet','--raw','-'],input=local.getvalue(),capture_output=True,timeout=3,check=False)
            if proc.returncode==0:
                qr=[line.strip()[:800] for line in proc.stdout[:8192].decode('utf-8','replace').splitlines() if line.strip()][:8]
        except (OSError,subprocess.TimeoutExpired):
            pass
    visual=None
    if poster:
        from ..posters import visual as describe
        visual=describe(image,size,bool(qr))
    ocr=''
    confidence=0
    if shutil.which('tesseract'):
        from ..ocr import extract_tesseract
        if visual and visual['box']:
            # Prevent QR noise in OCR. Never change the image used for QR or vision.
            image.paste("white",tuple(round(v*image.size[i%2]) for i,v in enumerate(visual['box'])))
            local=io.BytesIO()
            image.save(local,format='PNG')
        ocr,confidence=extract_tesseract(local.getvalue())
        if confidence<50: ocr=''
    return {'image_hash':hashlib.sha256(data).hexdigest(),'perceptual':f'{bits:016x}',
            'jpeg':output.getvalue(),'qr':qr,'ocr':ocr[:1200],'ocr_confidence':confidence,'visual':visual,
            'ocr_truncated':len(ocr)>1200,
            'sensitive_qr':any(value.lower().startswith(('wifi:','otpauth:','bitcoin:','ethereum:',
                'wxp:','weixin:','upi:','https://qr.alipay.com/','https://payapp.weixin.qq.com/')) for value in qr)}
