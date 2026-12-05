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
