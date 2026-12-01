"""Minimal flattened-device-tree writer for the synthetic emulation scenario and tests (DT spec v0.4 ch. 5).

Produces a version-17 blob with one memory reservation entry list (empty), /chosen (bootargs, initrd range),
/memory (one reg pair, #address-cells = #size-cells = 1) and a root compatible string. Invented content.
"""
import struct


def build(bootargs, initrd, memory, compatible=b'actions,atm7039\0', extra_nodes=0):
    strings = bytearray()
    offsets = {}

    def name_off(n):
        if n not in offsets:
            offsets[n] = len(strings)
            strings.extend(n.encode() + b'\0')
        return offsets[n]

    s = bytearray()

    def tag(t):
        s.extend(struct.pack('>I', t))

    def node(name):
        tag(1)
        s.extend(name.encode() + b'\0')
        while len(s) % 4:
            s.append(0)

    def prop(name, value):
        tag(3)
        s.extend(struct.pack('>II', len(value), name_off(name)))
        s.extend(value)
        while len(s) % 4:
            s.append(0)
    node('')
    prop('#address-cells', struct.pack('>I', 1))
    prop('#size-cells', struct.pack('>I', 1))
    prop('compatible', compatible)
    prop('model', b'synthetic RG35XX scenario\0')
    node('chosen')
    prop('bootargs', bootargs.encode() + b'\0')
    prop('linux,initrd-start', struct.pack('>I', initrd[0]))
    prop('linux,initrd-end', struct.pack('>I', initrd[1]))
    tag(2)
    node('memory')
    prop('device_type', b'memory\0')
    prop('reg', struct.pack('>II', *memory))
    tag(2)
    for i in range(extra_nodes):
        node(f'filler@{i:x}')
        prop('compatible', b'synthetic,filler\0')
        tag(2)
    tag(2)
    tag(9)
    rsv = struct.pack('>QQ', 0, 0)
    off_rsv = 40
    off_struct = off_rsv + len(rsv)
    off_strings = off_struct + len(s)
    total = off_strings + len(strings)
    header = struct.pack('>10I', 0xd00dfeed, total, off_struct, off_strings, off_rsv, 17, 16, 0, len(strings), len(s))
    return header + rsv + bytes(s) + bytes(strings)
