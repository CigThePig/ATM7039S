#ifndef DIAG_FDT_H
#define DIAG_FDT_H
#include "rt.h"

#define FDT_MAX_SIZE 0x10000u       /* export limit; larger trees are rejected (status INVALID) */

enum { FDT_OK = 0, FDT_BAD_ALIGN = 1, FDT_BAD_RANGE = 2, FDT_BAD_MAGIC = 3, FDT_BAD_VERSION = 4, FDT_BAD_SIZE = 5,
       FDT_BAD_LAYOUT = 6 };

struct fdt_info {
    u32 ptr, magic, totalsize, off_struct, off_strings, off_rsvmap, version, last_comp, boot_cpuid;
    u32 size_strings, size_struct;
    int problem;
    bool valid, walk_complete, have_bootargs, have_memory;
    u32 nodes, props, rsv_entries;
    u32 initrd_start, initrd_end, mem_base, mem_size;
    char bootargs[160];
};

int fdt_validate(u32 ptr, struct fdt_info *fi);
void fdt_summarise(struct fdt_info *fi);
#endif
