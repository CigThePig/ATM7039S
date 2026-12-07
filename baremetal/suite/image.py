"""Card images of the test suite: the reviewed payload with a plan written into its plan slot.

compose() is what card.py installs; inspect() recognises any such image (reviewed payload outside the slot, a
valid plan or an empty slot inside it) and is how card.py tells a suite image from an unknown file. Pure Python;
no toolchain needed. The legacy uImage packing is the first payload's (baremetal/build.py)."""
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plan as planmod  # noqa: E402

MANIFEST = HERE / 'manifest.json'
HEADER = 64


class ImageError(ValueError):
    pass


def identities():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))['identities']


def _gen1():
    spec = importlib.util.spec_from_file_location('baremetal_gen1_for_suite', HERE.parent / 'build.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def payload_of(image):
    magic, _, _, size, load, entry = struct.unpack('>6I', image[:24])
    if magic != 0x27051956 or size != len(image) - HEADER or (load, entry) != (0x8000, 0x8000):
        raise ImageError('not a legacy kernel uImage loaded and entered at 0x8000')
    data = image[HEADER:]
    if struct.unpack('>I', image[4:8])[0] != zlib.crc32(image[:4] + bytes(4) + image[8:HEADER]) & 0xffffffff:
        raise ImageError('uImage header CRC mismatch')
    if struct.unpack('>I', image[24:28])[0] != zlib.crc32(data) & 0xffffffff:
        raise ImageError('uImage data CRC mismatch')
    return data


def _check_reviewed(payload, ident):
    slot = ident['plan_slot']
    off, size = slot['offset'], slot['size']
    if len(payload) != ident['payload']['size'] or off + size != len(payload):
        raise ImageError('payload size differs from the reviewed suite payload')
    reviewed = payload[:off] + bytes(size)
    if hashlib.sha256(reviewed).hexdigest() != ident['payload']['sha256']:
        raise ImageError('bytes outside the plan slot differ from the reviewed suite payload')
    return payload[off:off + size]


def compose(reviewed_image, plan_json, profile='full'):
    """Reviewed (empty-slot) image + plan dict -> (card image bytes, normalized plan)."""
    ident = identities()[profile]
    if hashlib.sha256(reviewed_image).hexdigest() != ident['image']['sha256']:
        raise ImageError(f'not the reviewed suite-{profile} image (SHA-256 differs from suite/manifest.json)')
    payload = payload_of(reviewed_image)
    _check_reviewed(payload, ident)
    block = planmod.encode(plan_json, profile)
    off = ident['plan_slot']['offset']
    new_payload = payload[:off] + block
    gen1 = _gen1()
    name = reviewed_image[32:64].rstrip(b'\0')
    old = gen1.IMAGE_NAME
    try:
        gen1.IMAGE_NAME = name
        image = gen1.uimage(new_payload)
    finally:
        gen1.IMAGE_NAME = old
    info = inspect(image)
    if info is None or info['plan'].get('empty'):
        raise ImageError('the composed image does not verify')
    return image, planmod.normalize(plan_json, profile)


def inspect(image):
    """dict(profile, build_id, plan) for a suite image, or None if the bytes are not one."""
    try:
        payload = payload_of(image)
    except (ImageError, struct.error):
        return None
    for profile, ident in identities().items():
        try:
            block = _check_reviewed(payload, ident)
        except ImageError:
            continue
        try:
            plan = planmod.decode(block)
        except planmod.PlanError as e:
            plan = dict(empty=False, invalid=str(e))
        return dict(profile=profile, build_id=ident['build_id'], plan=plan,
                    image_sha256=hashlib.sha256(image).hexdigest())
    return None
