"""
The small forge scene in the progress display: a hammer striking a hot ingot on an anvil.

Frames are plain data, a list of (color, opacity, points) polygons in a WIDTH x HEIGHT
space, so the window and the browser page draw exactly the same picture.
"""
import math

WIDTH, HEIGHT = 132, 98
FPS = 30
LOOP = 32  # frames per hammer blow, a bit over a second

PIVOT = (122, 61)   # the hand holding the hammer
LIFT = 35           # degrees
HIT = (56, 55)      # where the hammer meets the ingot

ANVIL = [(8, 64), (32, 61), (104, 61), (104, 68), (84, 74), (78, 80), (82, 87), (92, 90), (92, 95),
         (36, 95), (36, 90), (46, 87), (50, 80), (44, 74), (30, 71), (16, 68)]
ANVIL_TOP = [(8, 64), (32, 61), (104, 61), (104, 63.5), (32, 63.5)]
HANDLE = [(62, 42.5), (124, 58), (123, 63), (61, 47.5)]
HEAD = [(47, 32), (65, 32), (65, 55), (47, 55)]
HEAD_FACES = [[(45.5, 50), (66.5, 50), (66.5, 55), (45.5, 55)], [(45.5, 32), (66.5, 32), (66.5, 37), (45.5, 37)]]
# direction (degrees), speed, size
SPARKS = [(200, 95, 2.0), (188, 118, 1.6), (218, 112, 1.9), (236, 96, 1.5), (342, 98, 2.0), (326, 112, 1.6),
          (354, 116, 1.5), (306, 92, 1.8), (173, 90, 1.4)]


def _lift(p):
    """How high the hammer is (0 on the ingot, 1 at the top) at phase p of a blow, 0 <= p < 1."""
    if p < 0.14:
        return 0.07 * math.sin(math.pi * p / 0.14)  # small bounce
    if p < 0.62:
        return 0.5 - 0.5 * math.cos(math.pi * (p - 0.14) / 0.48)
    if p < 0.74:
        return 1.0
    return 1 - ((p - 0.74) / 0.26) ** 2.4


def _turn(points, degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    px, py = PIVOT
    return [(px + (x - px) * c - (y - py) * s, py + (x - px) * s + (y - py) * c) for x, y in points]


def _dot(x, y, r):
    return [(x + r * math.cos(i * math.pi / 4), y + r * math.sin(i * math.pi / 4)) for i in range(8)]


def _mix(a, b, t):
    pairs = [(int(a[i:i + 2], 16), int(b[i:i + 2], 16)) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * t) for x, y in pairs)


def _scene(lift, heat, squash=0.0, spark_age=None):
    shapes = [("#64748B", 1, ANVIL), ("#94A3B8", 1, ANVIL_TOP)]
    top, wide = HIT[1] + 1.6 * squash, 2.5 * squash
    left, right = 38 - wide, 78 + wide
    shapes.append((_mix("#7C8798", "#F97316", heat), 1, [(left, 61), (left + 4, top), (right - 4, top), (right, 61)]))
    shapes.append((_mix("#A8B3C2", "#FFE49A", heat), 1,
                   [(left + 3.2, top + 1.2), (left + 4, top), (right - 4, top), (right - 3.2, top + 1.2)]))
    turn = LIFT * lift
    shapes.append(("#B7793F", 1, _turn(HANDLE, turn)))
    shapes.append(("#CBD5E1", 1, _turn(HEAD, turn)))
    shapes += [("#EEF2F7", 1, _turn(face, turn)) for face in HEAD_FACES]
    if spark_age is not None and spark_age < 0.6:
        fade = 1 - (spark_age / 0.6) ** 2
        for i, (angle, speed, size) in enumerate(SPARKS):
            a = math.radians(angle)
            start = HIT[0] + (13 if math.cos(a) > 0 else -13)
            x = start + speed * math.cos(a) * spark_age
            y = HIT[1] + speed * math.sin(a) * spark_age + 170 * spark_age ** 2
            shapes.append(("#FFE49A" if i % 2 else "#FDBA74", fade, _dot(x, y, size)))
    return [(color, round(alpha, 2), [(round(x, 1), round(y, 1)) for x, y in points])
            for color, alpha, points in shapes]


def working():
    """The frames of one blow; repeat them. The hammer hits in the first one."""
    return [_scene(_lift(i / LOOP), 1, max(0.0, 1 - i / 6), i / FPS) for i in range(LOOP)]


def still(state):
    """The picture when nothing moves: the ingot is hot, or cold if the release failed."""
    return _scene(0.55, 0 if state == "failed" else 1)
