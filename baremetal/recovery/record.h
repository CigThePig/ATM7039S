/* ATM7039S unified diagnostic record "A7DR" schema 1 (PR #12 part 3). Shared by the recovery stage (writer of the
 * header, directory, S0/S1 measurement sections and R0..R3 checkpoint slots), the instrumented kernel (CP slots,
 * linux/patches) and the L2 /init (reader; CP9..CP11 slots). Host parser: tools/diag_record.py.
 *
 * Location: the reserved no-map region [0x0fd2c000, 0x0fd3c000) (64 KiB, specifications/part3-profiles.json).
 * Same-boot only: nothing depends on DRAM retention across a reset. All fields little-endian.
 *
 *   header (64 B)     0 'A7DR'  4 u16 schema (1)  6 u16 header size (64)  8 u32 total size  12 u32 profile code
 *                     16 recovery build id (16 ASCII)  32 expected Linux build id (16 ASCII)  48 u32 inventory tag
 *                     52 u32 directory offset (64)  56 u16 section count  58 u16 flags  60 u32 CRC-32 of
 *                     [0, 60) followed by the directory bytes
 *   directory         section count x 16 B: u32 kind (fourcc), u32 offset, u32 capacity, u32 attributes
 *                     (bit 0 immutable after the handoff; bits 8..15 writer: 1 recovery, 2 kernel, 3 userspace)
 *   measurement sec.  16 B header: u32 'MSEC', u32 record count, u32 T0 at the first record, u32 CRC-32 of the
 *                     records; then 12 B records = diag-2 capture v1 records (u16 index into the recovery
 *                     inventory, u8 status, u8 sample, u32 raw value, u32 T0). The header is written LAST, so an
 *                     interrupted section has no 'MSEC' magic and is reported incomplete, never misread.
 *   checkpoint sec.   64 slots x 32 B, appended in order, never rewritten: u8 0xC5 marker, u8 writer, u16 code,
 *                     u32 status, u32 time domain, u32 time lo, u32 time hi, u32 aux0, u32 aux1, u32 CRC-32 of
 *                     [0, 28). The first slot without the marker (or with a bad CRC) ends the list.
 * Header and directory are immutable after the recovery stage finalises them; each section has its own integrity
 * check, so a Linux checkpoint written later never invalidates the bare-metal measurements. */
#ifndef RCV_RECORD_H
#define RCV_RECORD_H

#define REC_BASE        0x0fd2c000u
#define REC_SIZE        0x00010000u
#define REC_SCHEMA      1u
#define REC_HDR         64u
#define REC_DIR_OFF     64u
#define REC_SECTIONS    4u
#define REC_S0_OFF      0x0100u
#define REC_S0_CAP      0x3000u
#define REC_S1_OFF      0x3100u
#define REC_S1_CAP      0x1000u
#define REC_CP_OFF      0x4100u
#define REC_CP_SLOTS    64u
#define REC_CP_SLOT     32u
#define REC_CP_CAP      (REC_CP_SLOTS * REC_CP_SLOT)
#define REC_FREE_OFF    (REC_CP_OFF + REC_CP_CAP)

#define REC_FLAG_S0     0x0001u
#define REC_FLAG_S1     0x0002u
#define REC_FLAG_EXPORT 0x0004u     /* pre-Linux optical export shown before the jump */
#define REC_FLAG_TIMER  0x0008u     /* T0 time base verified advancing */

#define CP_MARKER       0xC5u
#define CP_WRITER_RCV   1u
#define CP_WRITER_KERN  2u
#define CP_WRITER_USER  3u
#define CP_TIME_T0      1u          /* raw SoC T0 count, nominal 24 MHz (not physically verified), 32-bit */
#define CP_TIME_LINUX   2u          /* Linux local_clock() nanoseconds since kernel start (64-bit) */
#define CP_TIME_MONO    3u          /* userspace CLOCK_MONOTONIC nanoseconds (64-bit) */
#define CP_ST_REACHED   0u          /* the step completed before the slot was written */
#define CP_ST_LATE      1u          /* completed earlier; recorded at the first point a slot could be written */
#define CP_ST_FAILED    2u          /* the step was attempted and failed (aux holds the reason) */
#define CP_ST_INFO      3u          /* informational (e.g. termination requested) */

#define CP_R0           0x0100u
#define CP_R1           0x0101u
#define CP_R2           0x0102u
#define CP_R3           0x0103u
#endif
