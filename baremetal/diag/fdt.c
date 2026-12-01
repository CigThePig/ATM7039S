/* Validation of the incoming device-tree pointer (R2) before any byte of it is read beyond the 40-byte header,
 * and a minimal, bounded walk for the on-screen summary (/chosen bootargs, initrd, /memory reg). The complete
 * blob is exported and parsed on the host (capture_format.py); nothing here trusts an unvalidated length. */
#include "rt.h"
#include "fdt.h"

#define FDT_MAGIC 0xd00dfeedu
#define DRAM_TOP  0x10000000u       /* 256 MiB, the bank U-Boot reports on this unit; checked against /memory */

static bool overlaps(u32 a, u32 n, u32 b, u32 m)
{
    return a < b + m && b < a + n;
}

int fdt_validate(u32 ptr, struct fdt_info *fi)
{
    memset(fi, 0, sizeof(*fi));
    fi->ptr = ptr;
    if (ptr & 3u)
        return fi->problem = FDT_BAD_ALIGN;
    /* The header must lie in DRAM below 256 MiB and outside the runtime's own RAM and the framebuffer. */
    if (ptr < 0x8000u || ptr > DRAM_TOP - 40u)
        return fi->problem = FDT_BAD_RANGE;
    if (overlaps(ptr, 40, 0x00100000u, 0x00200000u) || overlaps(ptr, 40, FB_BASE, FB_END - FB_BASE))
        return fi->problem = FDT_BAD_RANGE;
    const u8 *h = (const u8 *)ptr;
    fi->magic = rd_be32(h);
    if (fi->magic != FDT_MAGIC)
        return fi->problem = FDT_BAD_MAGIC;
    fi->totalsize = rd_be32(h + 4);
    fi->off_struct = rd_be32(h + 8);
    fi->off_strings = rd_be32(h + 12);
    fi->off_rsvmap = rd_be32(h + 16);
    fi->version = rd_be32(h + 20);
    fi->last_comp = rd_be32(h + 24);
    fi->boot_cpuid = rd_be32(h + 28);
    fi->size_strings = rd_be32(h + 32);
    fi->size_struct = rd_be32(h + 36);
    if (fi->version < 16 || fi->last_comp > 17)
        return fi->problem = FDT_BAD_VERSION;
    if (fi->totalsize < 40u || fi->totalsize > FDT_MAX_SIZE || ptr + fi->totalsize > DRAM_TOP ||
        overlaps(ptr, fi->totalsize, 0x00100000u, 0x00200000u) || overlaps(ptr, fi->totalsize, FB_BASE, FB_END - FB_BASE))
        return fi->problem = FDT_BAD_SIZE;
    if (fi->off_rsvmap < 40u || fi->off_rsvmap % 8u || fi->off_rsvmap >= fi->totalsize ||
        fi->off_struct % 4u || fi->off_struct > fi->totalsize || fi->size_struct > fi->totalsize - fi->off_struct ||
        fi->off_strings > fi->totalsize || fi->size_strings > fi->totalsize - fi->off_strings)
        return fi->problem = FDT_BAD_LAYOUT;
    fi->valid = true;
    return FDT_OK;
}

static u32 be(const struct fdt_info *fi, u32 off)
{
    return rd_be32((const u8 *)(fi->ptr + off));
}

/* Bounded walk of the structure block. Records the first bytes of /chosen/bootargs, the initrd range and the
 * first /memory reg pair (assumes #address-cells = #size-cells = 1, which the summary states; the host parser
 * decodes the real cells). */
void fdt_summarise(struct fdt_info *fi)
{
    if (!fi->valid)
        return;
    u32 off = fi->off_struct, end = fi->off_struct + fi->size_struct;
    int depth = 0, in_chosen = 0, in_memory = 0;
    u32 guard = 0;
    while (off + 4 <= end && guard++ < 200000u) {
        u32 tag = be(fi, off);
        off += 4;
        if (tag == 1) {                              /* FDT_BEGIN_NODE: NUL-terminated name, padded to 4 */
            const char *name = (const char *)(fi->ptr + off);
            u32 n = 0;
            while (off + n < end && name[n])
                n++;
            if (off + n >= end)
                break;
            depth++;
            if (depth == 2) {
                in_chosen = n == 6 && !memcmp(name, "chosen", 6);
                in_memory = n >= 6 && !memcmp(name, "memory", 6) && (n == 6 || name[6] == '@');
            }
            fi->nodes++;
            off += (n + 4u) & ~3u;
        } else if (tag == 2) {                       /* FDT_END_NODE */
            if (depth == 2)
                in_chosen = in_memory = 0;
            depth--;
        } else if (tag == 3) {                       /* FDT_PROP: len, nameoff, value */
            if (off + 8 > end)
                break;
            u32 len = be(fi, off), nameoff = be(fi, off + 4);
            off += 8;
            if (len > end - off || nameoff >= fi->size_strings)
                break;
            const char *pname = (const char *)(fi->ptr + fi->off_strings + nameoff);
            u32 room = fi->size_strings - nameoff;
            if (depth == 2 && in_chosen) {
                if (room >= 9 && !memcmp(pname, "bootargs", 9)) {
                    u32 n = len < sizeof(fi->bootargs) - 1 ? len : sizeof(fi->bootargs) - 1;
                    memcpy(fi->bootargs, (const void *)(fi->ptr + off), n);
                    fi->bootargs[n] = 0;
                    fi->have_bootargs = true;
                } else if (room >= 19 && !memcmp(pname, "linux,initrd-start", 19) && len >= 4) {
                    fi->initrd_start = be(fi, off + len - 4);
                } else if (room >= 17 && !memcmp(pname, "linux,initrd-end", 17) && len >= 4) {
                    fi->initrd_end = be(fi, off + len - 4);
                }
            } else if (depth == 2 && in_memory && room >= 4 && !memcmp(pname, "reg", 4) && len >= 8) {
                fi->mem_base = be(fi, off);
                fi->mem_size = be(fi, off + 4);
                fi->have_memory = true;
            }
            fi->props++;
            off += (len + 3u) & ~3u;
        } else if (tag == 4) {                       /* FDT_NOP */
            continue;
        } else if (tag == 9) {                       /* FDT_END */
            fi->walk_complete = true;
            break;
        } else {
            break;
        }
    }
    /* memory reservation block: count entries (bounded by the block, max 64) */
    for (u32 o = fi->off_rsvmap; o + 16 <= fi->totalsize && fi->rsv_entries < 64; o += 16) {
        if (!be(fi, o) && !be(fi, o + 4) && !be(fi, o + 8) && !be(fi, o + 12))
            break;
        fi->rsv_entries++;
    }
}
