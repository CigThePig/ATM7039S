#ifndef DIAG_EXPORT_H
#define DIAG_EXPORT_H
#include "rt.h"

#define EXPORT_MAX        (160u * 1024u)
#define EXPORT_MAX_FRAMES 200u
#define EXPORT_QR_RIGHT   (12 + (97 + 8) * 4)   /* first free column right of the QR symbol */

struct export_state {
    u32 capture_id, raw_len, stream_len, compression, frame_len;
    u16 frames, checkpoint;
};
extern struct export_state ex;

u32 export_prepare(const u8 *capture, u32 len, u32 capture_id, const u8 sha[32], const char build_id[16],
                   u32 inventory_tag, u16 flags, int checkpoint, void (*progress)(u32 done, u32 total));
void export_draw(u32 index);
#endif
