import base64
import io

from PIL import Image, ImageOps
from rest_framework.exceptions import ValidationError

MAX_BYTES = 4 * 1024 * 1024


def clean(data):
    """Turn an uploaded photo into a small JPEG. Re-encoding also removes hidden data such as GPS position."""
    try:
        raw = base64.b64decode(data.partition(',')[2] if data.startswith('data:') else data, validate=True)
        if len(raw) > MAX_BYTES:
            raise ValidationError('The photo is too large (4 MB at most).')
        image = Image.open(io.BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP'])
        if image.width * image.height > 40_000_000:
            raise ValidationError('The photo has too many pixels.')
        image = ImageOps.exif_transpose(image).convert('RGB')
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError('The photo is not a valid JPEG, PNG or WebP image.')
    out = io.BytesIO()
    ImageOps.fit(image, (320, 320)).save(out, 'JPEG', quality=80)
    return out.getvalue()


def data_uri(photo):
    return 'data:image/jpeg;base64,' + base64.b64encode(bytes(photo)).decode() if photo else None
