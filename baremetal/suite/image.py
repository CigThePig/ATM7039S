"""Card images of the test suite: the reviewed payload with a plan written into its plan slot.

compose() is what card.py installs; inspect() recognises any such image (reviewed payload outside the slot, a
valid plan or an empty slot inside it) and is how card.py tells a suite image from an unknown file. Pure Python;
no toolchain needed. The legacy uImage packing is the first payload's (baremetal/build.py)."""
import hashlib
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


def payload_of(image):
    if len(image) < HEADER:
        raise ImageError('short legacy uImage header')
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
    if (size != planmod.PLAN_SLOT_SIZE or off < 0 or off + size != len(payload) or
            len(payload) != ident['payload']['size']):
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
    if any(_check_reviewed(payload, ident)):
        raise ImageError('the reviewed image has a nonempty plan slot')
    normalized = planmod.normalize(plan_json, profile)
    block = planmod.encode(plan_json, profile)
    off = ident['plan_slot']['offset']
    new_payload = payload[:off] + block
    header = bytearray(reviewed_image[:HEADER])
    struct.pack_into('>I', header, 24, zlib.crc32(new_payload))
    struct.pack_into('>I', header, 4, 0)
    struct.pack_into('>I', header, 4, zlib.crc32(header))
    image = bytes(header) + new_payload
    info = inspect(image)
    if info is None or info['plan'].get('empty'):
        raise ImageError('the composed image does not verify')
    normalized['crc32'] = f"{info['plan']['crc32']:08x}"
    return image, normalized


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
        # Reconstruct the empty-slot image using this exact header. Only the CRC fields may differ.
        header = bytearray(image[:HEADER])
        struct.pack_into('>I', header, 4, 0)
        struct.pack_into('>I', header, 24, zlib.crc32(payload[:-len(block)] + bytes(len(block))))
        struct.pack_into('>I', header, 4, zlib.crc32(header))
        if hashlib.sha256(header + payload[:-len(block)] + bytes(len(block))).hexdigest() != ident['image']['sha256']:
            continue
        try:
            plan = planmod.decode(block, profile)
        except planmod.PlanError:
            continue
        return dict(profile=profile, build_id=ident['build_id'], plan=plan,
                    image_sha256=hashlib.sha256(image).hexdigest())
    return None
