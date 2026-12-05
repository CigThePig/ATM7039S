/* Force-included (clang -include) ONLY when the recovery stage compiles the pinned diag-2 transport
 * baremetal/diag/pmic.c (rcv-diag-2, PR #12 part 4 corrective phase 2). pmic.c itself is not modified: its SHA-256
 * stays pinned in diag2-reuse.json and the diag-2 images are unaffected.
 *
 * The two hardware primitives pmic.c uses are renamed to recovery-stage wrappers (main.c, "termination
 * observation"). Each wrapper performs exactly the original access, in the original order, and returns the original
 * result. While observation is switched on (only inside power_down(), never during power-key polling) the wrappers
 * also record what the transport did: the command word, the bytes queued, every FIFOSTAT poll, the CMD read-back,
 * the error path, T0 timestamps, and one CMD and one STAT read taken right after the poll that ended the transfer.
 * Those two extra reads (reviewed, read-only, no documented side effect) and the T0 reads are the only additional
 * hardware accesses; no write is added, changed or reordered. build.py checks that i2c_write32 is called only
 * from the wrapper, and the wrapper only from pmic.c's transport functions. */
#ifndef ATM7039S_PMIC_OBS_H
#define ATM7039S_PMIC_OBS_H
#define i2c_write32  rcv_obs_i2c_write32
#define probe_read32 rcv_obs_probe_read32
#endif
