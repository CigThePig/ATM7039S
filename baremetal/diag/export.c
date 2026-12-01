/* Optical export (protocol v1, decoder: baremetal/diag/decode_capture.py).
 *
 * capture bytes --LZ (or stored)--> stream --split--> frames --QR v20-M, 4 px/module--> screen
 *
 * Frame (binary, QR byte mode):  0  'A','7'        magic
 *                                 2  u8  version (1)
 *                                 3  u8  type: 0 = manifest, 1 = data
 *                                 4  u32 capture id
 *                                 8  u16 frame index (0 = manifest)
 *                                10  u16 frame count (including the manifest)
 *                                12  u16 payload length
 *                                14  u16 checkpoint (0 = A, 1 = final)
 *                                16  payload
 *                              16+n  u32 CRC-32 of bytes [0, 16+n)
 * Manifest payload: u32 raw length, u32 stream length, u8 compression (0 stored, 1 LZ), u8 profile,
 *                   u16 flags, 32-byte SHA-256 of capture bytes [0, raw length - 32) (= its trailer), 16-byte build id, u32 inventory tag.
 * LZ stream: control byte c < 0x80: c+1 literal bytes follow; c >= 0x80: copy (c & 0x7f) + 3 bytes from
 *            distance d (u16 little-endian, 1..65535) back in the output. */
#include "rt.h"
#include "export.h"
#include "third_party/qrcodegen/qrcodegen.h"

#define QR_VERSION   20
#define QR_BUF       qrcodegen_BUFFER_LEN_FOR_VERSION(QR_VERSION)
#define FRAME_HDR    16
#define FRAME_DATA   640              /* <= 666 - 16 - 4 (v20-M byte capacity) */
#define MODULE_PX    4
#define QR_X         12
#define QR_Y         36

static u8 stream[EXPORT_MAX];
static u32 lz_head[4096];
static u8 qr_codes[EXPORT_MAX_FRAMES][QR_BUF];
static u8 qr_temp[QR_BUF];
static u8 frame_buf[FRAME_HDR + FRAME_DATA + 4];

struct export_state ex;

static u32 lz_compress(const u8 *in, u32 n, u8 *out, u32 cap)
{
    u32 ip = 0, op = 0, lit_start = 0;
    for (int i = 0; i < 4096; i++)
        lz_head[i] = 0xffffffffu;
#define FLUSH_LIT(upto) do { \
        u32 _p = lit_start; \
        while (_p < (upto)) { \
            u32 _k = (upto) - _p > 128 ? 128 : (upto) - _p; \
            if (op + 1 + _k > cap) return 0; \
            out[op++] = (u8)(_k - 1); \
            memcpy(out + op, in + _p, _k); op += _k; _p += _k; \
        } } while (0)
    while (ip + 3 <= n) {
        u32 h = ((u32)in[ip] * 2654435761u ^ (u32)in[ip + 1] << 8 ^ in[ip + 2]) >> 4 & 4095u;
        u32 cand = lz_head[h];
        lz_head[h] = ip;
        u32 len = 0;
        if (cand != 0xffffffffu && ip - cand <= 65535u) {
            while (ip + len < n && len < 130 && in[cand + len] == in[ip + len])
                len++;
        }
        if (len >= 3) {
            FLUSH_LIT(ip);
            if (op + 3 > cap)
                return 0;
            out[op++] = (u8)(0x80 | (len - 3));
            wr_le16(out + op, ip - cand);
            op += 2;
            ip += len;
            lit_start = ip;
        } else {
            ip++;
        }
    }
    FLUSH_LIT(n);
#undef FLUSH_LIT
    return op;
}

static void build_frame(u32 index, const u8 *payload, u32 len, int type)
{
    u8 *f = frame_buf;
    f[0] = 'A';
    f[1] = '7';
    f[2] = 1;
    f[3] = (u8)type;
    wr_le32(f + 4, ex.capture_id);
    wr_le16(f + 8, index);
    wr_le16(f + 10, ex.frames);
    wr_le16(f + 12, len);
    wr_le16(f + 14, ex.checkpoint);
    memcpy(f + FRAME_HDR, payload, len);
    wr_le32(f + FRAME_HDR + len, crc32(0, f, FRAME_HDR + len));
    ex.frame_len = FRAME_HDR + len + 4;
}

static bool encode_frame(u32 index)
{
    memcpy(qr_temp, frame_buf, ex.frame_len);
    return qrcodegen_encodeBinary(qr_temp, ex.frame_len, qr_codes[index], qrcodegen_Ecc_MEDIUM, QR_VERSION,
                                  QR_VERSION, qrcodegen_Mask_AUTO, false);
}

/* Prepare every frame of one export (checkpoint 0 = A, 1 = final). Returns the number of frames or 0. */
u32 export_prepare(const u8 *capture, u32 len, u32 capture_id, const u8 sha[32], const char build_id[16],
                   u32 inventory_tag, u16 flags, int checkpoint, void (*progress)(u32 done, u32 total))
{
    memset(&ex, 0, sizeof(ex));
    ex.capture_id = capture_id;
    ex.checkpoint = (u16)checkpoint;
    ex.raw_len = len;
    u32 slen = len <= EXPORT_MAX ? lz_compress(capture, len, stream, EXPORT_MAX) : 0;
    ex.compression = 1;
    if (slen == 0 || slen >= len) {
        if (len > EXPORT_MAX)
            return 0;
        memcpy(stream, capture, len);
        slen = len;
        ex.compression = 0;
    }
    ex.stream_len = slen;
    u32 data_frames = (slen + FRAME_DATA - 1) / FRAME_DATA;
    if (data_frames + 1 > EXPORT_MAX_FRAMES)
        return 0;
    ex.frames = (u16)(data_frames + 1);
    u8 m[64];
    wr_le32(m, len);
    wr_le32(m + 4, slen);
    m[8] = (u8)ex.compression;
    m[9] = (u8)DIAG_PROFILE;
    wr_le16(m + 10, flags);
    memcpy(m + 12, sha, 32);
    memcpy(m + 44, build_id, 16);
    wr_le32(m + 60, inventory_tag);
    build_frame(0, m, 64, 0);
    if (!encode_frame(0))
        return 0;
    for (u32 i = 0; i < data_frames; i++) {
        u32 off = i * FRAME_DATA, n = slen - off < FRAME_DATA ? slen - off : FRAME_DATA;
        build_frame(i + 1, stream + off, n, 1);
        if (!encode_frame(i + 1))
            return 0;
        if (progress)
            progress(i + 1, data_frames);
    }
    return ex.frames;
}

void export_draw(u32 index)
{
    const u8 *qr = qr_codes[index];
    int size = qrcodegen_getSize(qr);
    int quiet = 4, full = (size + 2 * quiet) * MODULE_PX;
    fb_rect(QR_X, QR_Y, full, full, C_WHITE);
    for (int y = 0; y < size; y++) {
        for (int x = 0; x < size; x++) {
            if (qrcodegen_getModule(qr, x, y))
                fb_rect(QR_X + (x + quiet) * MODULE_PX, QR_Y + (y + quiet) * MODULE_PX, MODULE_PX, MODULE_PX,
                        C_BLACK);
        }
    }
}
