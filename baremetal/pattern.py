"""The expected diagnostic pattern, written from the specification (not from the assembly).

The tests compare the emulated framebuffer with this module, and build.py renders it as the reference picture
for the operator guide. Pixel values are 32-bit words as stored in memory (little-endian), layout 0xAARRGGBB.
"""
FB_BASE = 0x0FC00000
WIDTH, HEIGHT = 640, 480
STRIDE = WIDTH * 4
FB_END = FB_BASE + HEIGHT * STRIDE           # 0x0fd2c000: the U-Boot active framebuffer end

WHITE, BLACK = 0xFFFFFFFF, 0xFF000000
RED, GREEN, BLUE = 0xFFFF0000, 0xFF00FF00, 0xFF0000FF

BORDER = 8
MARKER = (16, 64)                            # orientation square, x and y in [16, 64)
CHECKER_X, CHECKER_Y, CHECKER_SIZE, SQUARE = 224, 144, 192, 32
BAND_EDGES = (213, 428)

DESCRIPTION = ('8-pixel white border; white 48x48 orientation square at the top-left (x,y 16..63); '
               'red | green | blue vertical bands split at x=213 and x=428; centred 192x192 black/white '
               'checkerboard of 32-pixel squares at x 224..415, y 144..335, top-left square black')


def pixel(x, y):
    if x < BORDER or x >= WIDTH - BORDER or y < BORDER or y >= HEIGHT - BORDER:
        return WHITE
    if MARKER[0] <= x < MARKER[1] and MARKER[0] <= y < MARKER[1]:
        return WHITE
    if CHECKER_X <= x < CHECKER_X + CHECKER_SIZE and CHECKER_Y <= y < CHECKER_Y + CHECKER_SIZE:
        square = (x - CHECKER_X) // SQUARE + (y - CHECKER_Y) // SQUARE
        return BLACK if square % 2 == 0 else WHITE
    if x < BAND_EDGES[0]:
        return RED
    if x < BAND_EDGES[1]:
        return GREEN
    return BLUE


def framebuffer_bytes():
    """The complete expected framebuffer contents [FB_BASE, FB_END)."""
    return b''.join(pixel(x, y).to_bytes(4, 'little') for y in range(HEIGHT) for x in range(WIDTH))
