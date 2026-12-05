# L0-INPUT access and verification

## Target access review

| Register or interface | Operation and evidence |
| --- | --- |
| `0xb01600a0`, inherited GPIO gate | Read a 32-bit word before registration. Require bit 18. OBS-003 showed the gate already on. |
| `0xb01b0018`, COUTEN | Read, conditionally clear the requested bit, and verify it cleared before enabling input. |
| `0xb01b001c`, CINEN | Read, conditionally set the requested bit, and verify. The COUTEN and CINEN RMW operations preserve adjacent bits under the source-supported ordinary register semantics. |
| `0xb01b0020`, CDAT | Read the requested raw GPIO bit on sample. The polled consumer applies active-low polarity. |
| evdev | Open the exact named device and verify the expected EV_KEY capabilities. Opening can start the poller. Use EVIOCGKEY initially and after queue loss. Close the file on completion or error. |

Only C22–C25 are admitted. The [access contract](access-contract.json) defines the scoped target operations, and the [release evidence](https://github.com/CigThePig/ATM7039S/blob/adb-research-toolkit/adb_research/computational/dpad.md#independent-expectation) links the mappings, vendor pad table and OBS-003. The clock gate, pinmux and pull configuration are inherited. OBS-003 sampled GPIO with these inputs disabled. It leaves the electrical levels after enabling them unknown. Related pad tables show alternate SPI0 use and I²C3 sharing on C22/C25. Both legacy nodes are disabled in the reference. An undocumented board variant or alternate owner could affect transitions. No GPIO output, pinctrl, clock-setting, wake, IRQ, GPIO export or additional key path is added. A consumer bind error does not roll back earlier successful input directions. The dedicated L0-INPUT config removes `/dev/mem`. Linux stays on at completion. The separate L0 stage retains its reviewed power-down path.

## Verification and scope

| Check | What it covers |
| --- | --- |
| DT and resolved Kconfig | CPU0 L0 baseline plus the scoped provider and consumer, four exact pins and active-low flags, polling without repeat or wake, and only the expected Kconfig delta. |
| Linked ARM GPIO callbacks | Word-width operations, ordering, unrelated bits, configured no-writes, invalid offsets and sticky readback faults under a synthetic register model. |
| ARM parser fixture | Exact input ABI, input lifecycle, clean and lost data, bad snapshots and I/O errors. The fixture supplies syscall responses. |
| Packaged ARM /init in generic ARM Linux | Real evdev input opens and waits, four exact press/release pairs, final key states, repeat and loss counters and the 60-second window. The guest omits time32 compatibility, reproducing the condition that exposed the first-poll failure. |
| Original Koriki SD2 replay | Legacy image load, U-Boot acceptance, scripted POWER confirmation, recovery handoff and early Linux through `init_IRQ`. The original and corrected pilot traces are linked in PR #13. |
| Handheld | Pending. One observed trial establishes behavior on the unit used, including framebuffer visibility and recovery from the completion screen. |

The pilot ran the swap and polarity controls on its offline package. The integration CI uses the clean guest trace as its upload gate. It does not need the proprietary Koriki image, the early replay, Lean, the full firmware matrix or a handheld. See the owner guide for the selected artifact and the checks that ran on it.

## Published artifact

The [L0-INPUT job](https://github.com/CigThePig/ATM7039S/actions/runs/47559437962/job/145797040504) passed the build, DT and Kconfig checks, linked ARM GPIO and parser fixtures, and the real evdev regression. The downloaded ZIP matches GitHub's archive digest and the four manifest hashes. It passed the trusted installer check, legacy image CRCs, embedded zImage and /init identity checks, source input hashes and memory-plan verification. The [verified request](../../../baremetal/recovery/approval-request-l0-input.json) binds the source revision, archive and four boot hashes. The [CI guest record](../../../evidence/linux/l0-input-ci-evdev.json) binds the checked /init and lists all eight edges, final state, repeat count and queue loss.

A separate local LLVM 19 build passed the targeted DT, config, callback, fixture and real evdev checks. Fresh original Koriki SD2 firmware accepted that package and passed 16 composite checks through `init_IRQ`, before GPIO probe. Reassembly at the published source matched the four local boot-file bytes. The CI download uses LLVM 18 and carries its own identifiers. Its exact archive passed the packaged guest check. The original firmware replay used the local build. [Local verification record](../../../evidence/linux/l0-input-local-verification.json)

The local integration-delta validation ran 233 tests with 43 prerequisite skips and no failures or errors. The extended recovery emulation suite was disabled for that local pass. Canonical build-dependent checks, host-only requirements and unrelated opt-in firmware suites account for the remaining skips. Physical D-pad behavior and exit remain open. [One-session owner guide](../../../baremetal/recovery/L0-INPUT-PHYSICAL-TEST-GUIDE.md)
