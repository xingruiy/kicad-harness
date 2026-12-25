"""Drawing helpers in board coordinates (u, v): mm from the outline's top-left
corner, v down, placed on KiCad's page at `origin`."""
import math


def corners(r):
    return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]


def circle_pts(u, v, r, n=16):
    return [(u + r * math.cos(a * 2 * math.pi / n), v + r * math.sin(a * 2 * math.pi / n))
            for a in range(n)]
