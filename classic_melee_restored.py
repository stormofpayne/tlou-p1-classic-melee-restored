"""Classic Melee Restored - The Last of Us Part I (PC). Installer logic and command line.

Command line:  python classic_melee_restored.py install | uninstall | status "<game folder>"
The game folder is the one that contains tlou-i.exe. gui.py is the windowed front end (built with PyInstaller).

"install" does two things, always starting from the player's own unmodified game files:
 1. Game executables (tlou-i.exe and tlou-i-l.exe; a backup of each is kept as <exe>.original).
    Environmental takedowns against walls and low cover trigger as often as in the original game: Part I
    added per-surface vetoes to the melee wall detector (collision flag "NoMeleeKill" and object tag
    "disable-melee-env") plus an extra free-space validation in IsAgainstWallForMelee. All three are skipped.
 2. Game scripts. build/pc/main/bin.psarc is extracted to build/pc/main/bin (the game then reads the loose
    scripts) and renamed to bin.psarc.original. Five scripts are changed:
    - melee/t1x/stairs/joel-stairs-attacks.bin
        * stairs grab-and-throw finisher (joel-fist-stairs-up-finisher): ships complete in Part I but no
          move list uses it; it is added to the fist move lists. Human enemies only, as in the game data.
        * ledge kick (joel-inf-kick-off-edge, kick an enemy off an edge such as a bus roof): allowed once
          the enemy has taken a hit (health 95 % or less instead of 50 %), minimum drop 0.7 -> 0.4 m,
          clearance from walls 3.0 -> 1.5 m, and a copy for human enemies (the game only defines it for
          infected; the copy uses the human victim animation def-fist-kick-off-ledge, which ships unused).
    - weapon-gameplay.bin, melee/melee-lists.bin: the fist move lists get the two moves.
    - melee/buddy-standing/npc-vs-buddy-grabs.bin: rescue shout. As in the original game, Joel shouts
      ("Let her go!", "Son of a bitch!", "Get off!"...) when he hits the enemy that is grabbing his companion.
      Part I ships the lines but nothing requests them.
    - modules.bin: new file sizes and the new attacks among the module symbols.
"uninstall" restores the original executables and bin.psarc and deletes the loose script folder.

Every change is located by its content and checked against the expected original values. If anything does
not match (other game version, files changed by another mod) the installer stops before writing anything.
No game file is distributed with this program. Tested on the Steam version 1.1.5.
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

VERSION = "1.1.0"
MOD = "Classic Melee Restored"
EXES = ("tlou-i.exe", "tlou-i-l.exe")
MARKER = "classic_melee_restored.json"       # inside build/pc/main/bin: the loose folder was made by this mod
STATE = "classic_melee_restored.json"        # in the game folder: hashes of the patched executables
NO_WINDOW = 0x08000000                       # CREATE_NO_WINDOW, so tasklist does not flash a console


class Game:
    """Paths of one game installation."""

    def __init__(self, folder):
        self.dir = os.path.abspath(folder)
        self.main = os.path.join(self.dir, "build", "pc", "main")
        self.archive = os.path.join(self.main, "bin.psarc")
        self.original = self.archive + ".original"
        self.loose = os.path.join(self.main, "bin")
        self.staging = os.path.join(self.main, "bin.__classic_melee_restored")
        self.state = os.path.join(self.dir, STATE)
        self.oodle = os.path.join(self.dir, "oo2core_9_win64.dll")

    def exe(self, name):
        return os.path.join(self.dir, name)


class GameNotFound(Exception):
    pass


def find_game(folder):
    """Game for `folder`, which must contain tlou-i.exe."""
    if not folder or not os.path.isfile(os.path.join(folder, "tlou-i.exe")):
        raise GameNotFound("Could not find the game: tlou-i.exe is not in %s" % (folder or "(no folder)"))
    return Game(folder)


class ModError(Exception):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


# ==== 1. executables: environmental takedowns ============================================================
TAG = b"disable-melee-env\x00"
FUNC_NAME = b"bool __cdecl IsAgainstWallForMelee("


def sections(b):
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    if b[:2] != b"MZ" or b[pe:pe + 4] != b"PE\0\0" or struct.unpack_from("<H", b, pe + 24)[0] != 0x20B:
        raise ModError("not a 64-bit PE executable")
    n = struct.unpack_from("<H", b, pe + 6)[0]
    opt = pe + 24 + struct.unpack_from("<H", b, pe + 20)[0]
    out = []
    for i in range(n):
        o = opt + 40 * i
        vsize, va, rsize, raw = struct.unpack_from("<IIII", b, o + 8)
        out.append((b[o:o + 8].rstrip(b"\0").decode("latin1"), va, vsize, raw, rsize))
    return out


def off2rva(secs, off):
    for _, va, _, raw, rsize in secs:
        if raw <= off < raw + rsize:
            return va + off - raw
    raise ModError("offset %#x outside the sections" % off)


def text_range(secs):
    for name, _, _, raw, rsize in secs:
        if name == ".text":
            return raw, raw + rsize
    raise ModError("no .text section")


def functions(b, secs):
    """(begin, end) RVAs of every function listed in .pdata, sorted."""
    for name, _, vsize, raw, _ in secs:
        if name == ".pdata":
            out = []
            for i in range(vsize // 12):
                begin, end = struct.unpack_from("<II", b, raw + 12 * i)
                if begin:
                    out.append((begin, end))
            return sorted(out)
    raise ModError("no .pdata section")


def function_at(b, secs, funcs, off, what):
    """File offsets (start, end) of the function containing `off`."""
    rva = off2rva(secs, off)
    lo, hi = 0, len(funcs)
    while lo < hi:
        mid = (lo + hi) // 2
        if funcs[mid][0] <= rva:
            lo = mid + 1
        else:
            hi = mid
    if not lo or not funcs[lo - 1][0] <= rva < funcs[lo - 1][1]:
        raise ModError("%s: the reference is not inside a known function" % what)
    begin, end = funcs[lo - 1]
    return off - (rva - begin), off + (end - rva)


def one(regex, b, lo, hi, what):
    hits = [m for m in re.finditer(regex, b[lo:hi], re.S)]
    if len(hits) != 1:
        raise ModError("%s: expected 1 match, found %d" % (what, len(hits)))
    return lo + hits[0].start(), hits[0]


def rip_refs(b, secs, lo, hi, target_off, opcode):
    """Offsets of `opcode rel32` instructions in [lo, hi) whose RIP-relative operand is target_off."""
    target = off2rva(secs, target_off)
    out = []
    for m in re.finditer(re.escape(opcode), b[lo:hi]):
        p = lo + m.start()
        rel = struct.unpack_from("<i", b, p + len(opcode))[0]
        if off2rva(secs, p) + len(opcode) + 4 + rel == target:
            out.append(p)
    return out


def plan(b):
    """List of (offset, original bytes, new bytes, description) for an unpatched executable."""
    secs = sections(b)
    lo, hi = text_range(secs)
    funcs = functions(b, secs)
    edits = []

    # shr rdx,0x27 ; test r11b,dl ; je/jne rel32  -> Pat bit 39 (NoMeleeKill) on the low / high ray hit
    sig = rb"\x48\xc1\xea\x27\x41\x84\xd3\x0f"
    p, _ = one(sig + rb"\x84....", b, lo, hi, "NoMeleeKill (low ray)")
    rel = struct.unpack_from("<i", b, p + 9)[0]
    edits.append((p + 7, b[p + 7:p + 13], b"\xe9" + struct.pack("<i", rel + 1) + b"\x90",
                  "NoMeleeKill veto, low ray"))
    p2, _ = one(sig + rb"\x85....", b, lo, hi, "NoMeleeKill (high ray)")
    if function_at(b, secs, funcs, p, "NoMeleeKill") != function_at(b, secs, funcs, p2, "NoMeleeKill"):
        raise ModError("the two NoMeleeKill tests are not in the same function")
    edits.append((p2 + 7, b[p2 + 7:p2 + 13], b"\x90" * 6, "NoMeleeKill veto, high ray"))

    # bool ObjectAllowsMeleeEnv(obj): reads the "disable-melee-env" tag -> always true
    tag_off, _ = one(re.escape(TAG), b, 0, len(b), "disable-melee-env text")
    refs = rip_refs(b, secs, lo, hi, tag_off, b"\x4c\x8d\x05")
    if len(refs) != 1:
        raise ModError("disable-melee-env: expected 1 reference, found %d" % len(refs))
    start, end = function_at(b, secs, funcs, refs[0], "disable-melee-env")
    if b[start:start + 4] != bytes.fromhex("4883ec38") or end - start > 0x100 or b[end - 1] != 0xC3:
        raise ModError("disable-melee-env: unexpected function shape")
    edits.append((start, b[start:start + 3], b"\xb0\x01\xc3", "disable-melee-env tag ignored"))

    # IsAgainstWallForMelee(..., bool validate): `cmp byte [rsp+X], sil ; je rel32` taken when validate is
    # false. validate is the last stack argument, so it is the compare with the largest X.
    name_off, _ = one(re.escape(FUNC_NAME), b, 0, len(b), "IsAgainstWallForMelee text")
    refs = rip_refs(b, secs, lo, hi, name_off, b"\x48\x8d\x05")
    if len(refs) != 1:
        raise ModError("IsAgainstWallForMelee: expected 1 reference, found %d" % len(refs))
    start, end = function_at(b, secs, funcs, refs[0], "IsAgainstWallForMelee")
    cmps = [(struct.unpack_from("<I", b, start + m.start() + 4)[0], start + m.start())
            for m in re.finditer(rb"\x40\x38\xb4\x24..\x00\x00\x0f\x84....", b[start:end], re.S)]
    if not cmps:
        raise ModError("IsAgainstWallForMelee: validate test not found")
    disp = max(c[0] for c in cmps)
    last = [c[1] for c in cmps if c[0] == disp]
    early = b[start:end].count(b"\x40\x38\xb4\x24" + struct.pack("<I", disp) + b"\x74")
    if len(last) != 1 or early != 1:
        raise ModError("IsAgainstWallForMelee: validate test is not unique")
    p3 = last[0]
    rel = struct.unpack_from("<i", b, p3 + 10)[0]
    edits.append((p3 + 8, b[p3 + 8:p3 + 14], b"\xe9" + struct.pack("<i", rel + 1) + b"\x90",
                  "IsAgainstWallForMelee free-space validation skipped"))
    return edits


def apply_edits(b, edits):
    out = bytearray(b)
    for off, old, new, _ in edits:
        if len(old) != len(new) or bytes(out[off:off + len(old)]) != old:
            raise ModError("unexpected bytes at %#x" % off)
        out[off:off + len(new)] = new
    return bytes(out)


# ==== 2. scripts: stairs throw and ledge kick =============================================================
def sid64(s):
    h = 0xCBF29CE484222325
    for c in s.encode():
        h = ((h ^ c) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


HUMANS, INFECTED = 1 << 29, 1 << 36           # target-character-type bits used by melee-character-bit-check
# Ledge kick: victim health (% of maximum) at or below which it is allowed. The game ships 50 (half health);
# 95 means "after he has taken at least one hit".
KICK_HEALTH = 95.0
SYM_OPS = {19, 20, 21, 63, 64, 65, 68, 69, 70, 71, 72, 73, 74}
MOVE_OPS = {22, 23, 24, 67}
ARG_BASE = 49
FUNCTION, ARRAY = sid64("function"), sid64("array")
MELEE_ATTACK = sid64("melee-attack")
STAIRS_MODULE = "melee/t1x/stairs/joel-stairs-attacks"
# The four attacks the game ships in that module, and the copies made for the other victim type.
LEDGE_INTRO = sid64("joel-inf-kick-off-edge-intro")              # ledge kick, infected victims
LEDGE_KICK = sid64("joel-inf-kick-off-edge")
STAIRS_INTRO = sid64("joel-fist-stairs-up-finisher-intro")       # stairs throw, human victims
STAIRS_FIN = sid64("joel-fist-stairs-up-finisher")
LEDGE_NPC_INTRO = sid64("joel-npc-kick-off-edge-intro")          # copy: ledge kick, human victims
LEDGE_NPC_KICK = sid64("joel-npc-kick-off-edge")
STAIRS_INF_INTRO = sid64("joel-fist-v-inf-stairs-up-finisher-intro")   # copy: never added to any list
STAIRS_INF_FIN = sid64("joel-fist-v-inf-stairs-up-finisher")
CLONE_ID = {LEDGE_INTRO: LEDGE_NPC_INTRO, LEDGE_KICK: LEDGE_NPC_KICK,
            STAIRS_INTRO: STAIRS_INF_INTRO, STAIRS_FIN: STAIRS_INF_FIN}
CLONE_ANIM = {sid64("def-fist-stairs-up-finisher"): sid64("def-inf-fist-stairs-up-finisher"),
              sid64("def-inf-fist-kick-off-ledge"): sid64("def-fist-kick-off-ledge")}
NAMES = {sid64(n): n for n in ("melee-character-bit-check", "off-ledge-drop-distance", "against-wall-fw?",
                               "against-low-wall-fw?", "against-wall-back?", "against-low-wall-back?",
                               "will-this-kill?", "in-range-y?")}
WALL_CHECKS = {"against-wall-fw?", "against-low-wall-fw?", "against-wall-back?", "against-low-wall-back?"}


class Psarc:
    """PSARC archive with Oodle blocks (decompressed with the game's own oo2core_9_win64.dll)."""

    def __init__(self, path, oodle):
        dll = ctypes.CDLL(oodle)
        self.dec = dll.OodleLZ_Decompress
        self.dec.restype = ctypes.c_longlong
        self.dec.argtypes = [ctypes.c_char_p, ctypes.c_longlong, ctypes.c_char_p, ctypes.c_longlong, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_longlong, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_longlong, ctypes.c_int]
        self.f = open(path, "rb")
        magic, _, _, comp, toc_len, ent, n, self.block, _ = struct.unpack(">4sHH4sIIIII", self.f.read(32))
        if magic != b"PSAR" or comp != b"oodl" or self.block != 0x10000:
            raise ModError("bin.psarc has an unexpected format")
        toc = self.f.read(toc_len - 32)
        self.entries = [(toc[i * ent:i * ent + 16], struct.unpack(">I", toc[i * ent + 16:i * ent + 20])[0],
                         int.from_bytes(toc[i * ent + 20:i * ent + 25], "big"),
                         int.from_bytes(toc[i * ent + 25:i * ent + 30], "big")) for i in range(n)]
        bt = toc[n * ent:]
        self.blocks = [int.from_bytes(bt[i:i + 2], "big") for i in range(0, len(bt) - 1, 2)]
        self.by_md5 = {e[0]: i for i, e in enumerate(self.entries)}
        self.names = [x for x in re.split(r"[\n\x00]", self.read(0).decode("utf-8")) if x]
        if len(self.names) != n - 1:
            raise ModError("the file list of bin.psarc does not match its index")

    def read(self, idx):
        _, blk, usize, off = self.entries[idx]
        self.f.seek(off)
        out = bytearray()
        while len(out) < usize:
            z = self.blocks[blk]
            blk += 1
            want = min(self.block, usize - len(out))
            size = z if z else self.block
            chunk = self.f.read(size)
            if size == want:
                out += chunk
            else:
                buf = ctypes.create_string_buffer(want)
                if self.dec(chunk, len(chunk), buf, want, 1, 0, 0, None, 0, None, None, None, 0, 3) != want:
                    raise ModError("failed to decompress bin.psarc")
                out += buf.raw
        return bytes(out)

    def files(self):
        for name in self.names:
            idx = self.by_md5.get(hashlib.md5(name.encode()).digest())
            if idx is None:
                raise ModError("file without an entry in bin.psarc: " + name)
            yield name, self.read(idx)

    def close(self):
        self.f.close()


class DCFile:
    """header, text, then {u32 n, n bytes}: bit i of the bitmap flags the qword at 8*i as a pointer."""

    def __init__(self, data):
        if data[:4] != b"00CD":
            raise ModError("not a DC script file")
        self.text_size = struct.unpack_from("<I", data, 8)[0]
        n = struct.unpack_from("<I", data, self.text_size)[0]
        if self.text_size + 4 + n != len(data) or n != ((self.text_size + 7) // 8 + 7) // 8:
            raise ModError("DC script file with an unexpected trailer")
        self.b = bytearray(data[:self.text_size])
        self.bitmap = bytearray(data[self.text_size + 4:])

    def q(self, o):
        return struct.unpack_from("<Q", self.b, o)[0]

    def setq(self, o, v):
        struct.pack_into("<Q", self.b, o, v)

    def is_pointer(self, o):
        return bool(self.bitmap[(o // 8) >> 3] >> ((o // 8) & 7) & 1)

    def qwords(self, value):
        return [o for o in range(0, self.text_size - 7, 8) if self.q(o) == value]

    def entries_ids(self):
        n, table = struct.unpack_from("<iQ", self.b, 0x14)
        return [self.q(table + 24 * i) for i in range(n)]

    def append(self, payload, pointers=()):
        """Append 8-aligned data at the end of the text; `pointers` are payload offsets that hold pointers."""
        if len(payload) % 8:
            raise ModError("appended data must be a multiple of 8 bytes")
        self.b += b"\0" * (-len(self.b) % 8)
        off = len(self.b)
        self.b += payload
        self.text_size = len(self.b)
        self.bitmap += b"\0" * ((self.text_size // 8 + 7) // 8 - len(self.bitmap))
        for p in pointers:
            i = (off + p) // 8
            self.bitmap[i >> 3] |= 1 << (i & 7)
        return off

    def tobytes(self):
        if len(self.bitmap) != ((self.text_size + 7) // 8 + 7) // 8:
            raise ModError("pointer map with an unexpected size")
        for i in range(self.text_size // 8):
            if self.bitmap[i >> 3] >> (i & 7) & 1 and not 0 < self.q(8 * i) <= self.text_size:
                raise ModError("pointer outside the file at %#x" % (8 * i))
        out = bytearray(self.b)
        struct.pack_into("<I", out, 8, self.text_size)
        return bytes(out) + struct.pack("<I", len(self.bitmap)) + bytes(self.bitmap)

    def lambdas(self):
        return [o for o in range(0, self.text_size - 0x30, 8)
                if self.q(o + 0x10) == FUNCTION and self.q(o + 0x28) == 0xDEADBEEF1337F00D]

    def instructions(self, lam):
        code = self.q(lam)
        for i in range(20000):
            o = code + 8 * i
            yield i, self.b[o], self.b[o + 1], self.b[o + 2], self.b[o + 3]
            if self.b[o] == 0:
                return
        raise ModError("script function without an end")

    def calls(self, lam):
        """(name, [argument provenance]) per call; provenance is ("sym", index, value), ("arg", n) or None."""
        syms = self.q(lam + 8)
        reg, out = {}, []
        for _, op, dst, a, b2 in self.instructions(lam):
            if op in MOVE_OPS:
                reg[dst] = reg.get(a, ("arg", a - ARG_BASE) if a >= ARG_BASE else None)
            elif op in SYM_OPS:
                reg[dst] = ("sym", a, self.q(syms + 8 * a))
            elif op in (27, 28):
                fn = reg.get(a)
                out.append((NAMES.get(fn[2]) if fn and fn[0] == "sym" else None,
                            [reg.get(ARG_BASE + k, ("arg", k)) for k in range(b2)]))
                reg[dst] = None
            elif op not in (0, 45, 46, 47, 93):
                reg[dst] = None
        return out

    def loads(self, lam, index):
        return sum(1 for _, op, _, a, _ in self.instructions(lam) if op in SYM_OPS and a == index)


def f32(v):
    return struct.unpack("<I", struct.pack("<f", v))[0]


def edit_stairs(data):
    dc = DCFile(data)
    masks, drops, walls, health = {}, {}, {}, {}
    for lam in dc.lambdas():
        syms = dc.q(lam + 8)
        calls = dc.calls(lam)
        uses = {}
        for name, args in calls:
            for k, a in enumerate(args):
                if a and a[0] == "sym":
                    uses.setdefault(a[1], []).append((name, k))
        # Start condition of the ledge kick: the only one that checks both the height difference and
        # (will-this-kill? attacker defender 50.0), i.e. "victim at half health or less".
        if any(name == "in-range-y?" for name, _ in calls):
            for name, args in calls:
                if name == "will-this-kill?" and len(args) == 3 and args[2] and args[2][0] == "sym":
                    idx = args[2][1]
                    if uses[idx] != [("will-this-kill?", 2)] or dc.loads(lam, idx) != 1:
                        raise ModError("the ledge kick health threshold is used for something else")
                    health[syms + 8 * idx] = args[2][2]
        for name, args in calls:
            if name == "melee-character-bit-check" and len(args) >= 2 and args[0] == ("arg", 2) \
                    and args[1] and args[1][0] == "sym" and args[1][2] in (HUMANS, INFECTED):
                idx = args[1][1]
                if any(u != ("melee-character-bit-check", 1) for u in uses[idx]) or dc.loads(lam, idx) != len(uses[idx]):
                    raise ModError("the victim type mask is used for something else")
                masks[syms + 8 * idx] = args[1][2]
            if name in WALL_CHECKS and len(args) >= 4 and args[3] and args[3][0] == "sym":
                idx = args[3][1]
                if any(u[0] not in WALL_CHECKS or u[1] != 3 for u in uses[idx]) or dc.loads(lam, idx) != len(uses[idx]):
                    raise ModError("the wall clearance is used for something else")
                walls[syms + 8 * idx] = args[3][2]
        if any(name == "off-ledge-drop-distance" for name, _ in calls):
            for _, op, _, a, _ in dc.instructions(lam):
                if op == 64 and dc.q(syms + 8 * a) & 0xFFFFFFFF == f32(0.7):
                    if dc.loads(lam, a) != 1:
                        raise ModError("the minimum drop is used more than once")
                    drops[syms + 8 * a] = dc.q(syms + 8 * a)
    # The file must be the one analysed: stairs finisher for humans, ledge kick for infected, each with the
    # victim animation of that skeleton (humans and infected use different skeletons, so an attack only
    # works for the type its victim animation was authored for).
    if sorted(masks.values()) != [HUMANS, HUMANS, INFECTED, INFECTED]:
        raise ModError("expected 2 human and 2 infected victim masks, found %s" % sorted(masks.values()))
    if len(drops) != 1 or len(walls) != 1 or list(walls.values())[0] & 0xFFFFFFFF != f32(3.0):
        raise ModError("ledge kick constants not found (drop 0.7, walls 3.0)")
    for anim, other in CLONE_ANIM.items():
        if len(dc.qwords(anim)) != 3 or dc.qwords(other):
            raise ModError("victim animations: unexpected references")
    if len(health) != 1 or list(health.values())[0] & 0xFFFFFFFF != f32(50.0):
        raise ModError("ledge kick health threshold (50) not found")
    (off, old), = drops.items()
    dc.setq(off, (old & ~0xFFFFFFFF) | f32(0.4))
    (off, old), = walls.items()
    dc.setq(off, (old & ~0xFFFFFFFF) | f32(1.5))
    (off, old), = health.items()
    dc.setq(off, (old & ~0xFFFFFFFF) | f32(KICK_HEALTH))
    return clone_attacks(dc, masks), [
        "ledge kick: minimum drop 0.7 -> 0.4 m, clearance from walls 3.0 -> 1.5 m",
        "ledge kick: allowed once the enemy has taken a hit (health 50 -> %g %% or less)" % KICK_HEALTH,
        "ledge kick: copy for human enemies (victim animation def-fist-kick-off-ledge)"]


def clone_attacks(dc, masks):
    """Duplicate every definition of the module and turn the copy into the other victim type.

    New layout: [data][copy of data][entry table of 8][strings]. Pointers inside the copy are moved with it,
    pointers to strings follow the string table, so nothing has to be known about object sizes. In the copy
    the four attack ids, the victim-type masks and the victim animations are swapped."""
    b, text = dc.b, dc.text_size
    strings = struct.unpack_from("<I", b, 0xC)[0]                   # start of the string table
    n, table = struct.unpack_from("<iQ", b, 0x14)
    entries = [struct.unpack_from("<QQQ", b, table + 24 * i) for i in range(n)]
    slots = [o for o in range(0, text - 7, 8) if dc.is_pointer(o)]
    if strings % 8 or text % 8 or not 0 < strings < text or any(s >= strings for s in slots):
        raise ModError("the stairs attack file has an unexpected shape")
    if sorted(e[0] for e in entries) != sorted(CLONE_ID) or any(e[1] != MELEE_ATTACK for e in entries) \
            or not dc.is_pointer(0x18):
        raise ModError("the stairs attack file does not hold the 4 expected attacks")
    if any(dc.qwords(new) for new in CLONE_ID.values()):
        raise ModError("the stairs attack file already holds the copies")
    shift = strings + 24 * 2 * n                                    # bytes inserted before the string table
    data = bytes(b[:strings])
    out = bytearray(data + data + bytes(24 * 2 * n) + bytes(b[strings:]))
    bitmap = bytearray(((len(out) + 7) // 8 + 7) // 8)

    def flag(o):
        bitmap[(o // 8) >> 3] |= 1 << ((o // 8) & 7)

    for s in slots:
        v = dc.q(s)
        to_string = v >= strings
        struct.pack_into("<Q", out, s, v + shift if to_string else v)
        struct.pack_into("<Q", out, s + strings, v + shift if to_string else v + strings)
        flag(s)
        flag(s + strings)
    for o in range(strings, 2 * strings, 8):                        # the copy: other ids and animations
        v = struct.unpack_from("<Q", out, o)[0]
        v = CLONE_ID.get(v, CLONE_ANIM.get(v))
        if v is not None:
            if o - strings in slots:
                raise ModError("an identifier collides with a pointer")
            struct.pack_into("<Q", out, o, v)
    for off, old in masks.items():                                  # the copy: the other victim type
        if struct.unpack_from("<Q", out, off + strings)[0] != old:
            raise ModError("unexpected victim mask in the copy")
        struct.pack_into("<Q", out, off + strings, INFECTED if old == HUMANS else HUMANS)
    new_table = 2 * strings
    rows = sorted([(sid, typ, ptr) for sid, typ, ptr in entries]
                  + [(CLONE_ID[sid], typ, ptr + strings) for sid, typ, ptr in entries])
    for i, (sid, typ, ptr) in enumerate(rows):
        struct.pack_into("<QQQ", out, new_table + 24 * i, sid, typ, ptr)
        flag(new_table + 24 * i + 16)
        if struct.unpack_from("<Q", out, ptr)[0] != sid:
            raise ModError("an entry does not point to its attack")
    struct.pack_into("<I", out, 8, len(out))
    struct.pack_into("<I", out, 0xC, strings + shift)
    struct.pack_into("<iQ", out, 0x14, len(rows), new_table)
    result = bytes(out) + struct.pack("<I", len(bitmap)) + bytes(bitmap)
    check = DCFile(result)
    if check.tobytes() != result or sorted(check.entries_ids()) != sorted(list(CLONE_ID) + list(CLONE_ID.values())):
        raise ModError("the generated stairs attack file is not consistent")
    return result


def edit_list(data, label):
    """Add the stairs throw (humans) and the human copy of the ledge kick right after the ledge kick in the
    list that holds it. The infected copy of the stairs throw is deliberately left out of every list."""
    added = [STAIRS_INTRO, LEDGE_NPC_INTRO]
    dc = DCFile(data)
    if any(dc.qwords(a) for a in added + [STAIRS_INF_INTRO]):
        raise ModError("%s already references the new moves" % label)
    hits = dc.qwords(LEDGE_INTRO)
    if len(hits) != 1:
        raise ModError("%s: expected 1 reference to the ledge kick, found %d" % (label, len(hits)))
    holders = []
    for o in range(8, dc.text_size - 7, 8):                      # list struct: {..., u32 count, pointer to ids}
        ptr = dc.q(o)
        count = dc.q(o - 8)
        if dc.is_pointer(o) and 0 < count < 512 and ptr <= hits[0] < ptr + 8 * count and dc.q(ptr - 8) == ARRAY:
            holders.append((o, ptr, count))
    if len(holders) != 1:
        raise ModError("%s: move list not identified (%d candidates)" % (label, len(holders)))
    holder, ptr, count = holders[0]
    ids = [dc.q(ptr + 8 * i) for i in range(count)]
    if any(dc.is_pointer(ptr + 8 * i) for i in range(count)):
        raise ModError("%s: the move list holds pointers" % label)
    k = ids.index(LEDGE_INTRO) + 1
    ids = ids[:k] + added + ids[k:]
    new = dc.append(struct.pack("<%dQ" % (len(ids) + 1), ARRAY, *ids)) + 8
    dc.setq(holder, new)
    dc.setq(holder - 8, len(ids))
    return dc.tobytes(), ["%s: fist move list %d -> %d moves (stairs throw, ledge kick vs humans)"
                          % (label, count, len(ids))]


def edit_modules(data, sizes):
    """modules.bin: {module sid, file size, imports*, exports*, name*}. Update the sizes of the files that
    grew and list the four new attacks among the exports of the stairs module."""
    dc = DCFile(data)
    log = []
    info = None
    for module, (old, new) in sizes.items():
        offs = [o for o in dc.qwords(sid64(module)) if dc.q(o + 8) == old]
        if len(offs) != 1:
            raise ModError("modules.bin: size of %s not found" % module)
        dc.setq(offs[0] + 8, new)
        log.append("modules.bin: %s %d -> %d bytes" % (module, old, new))
        if module == STAIRS_MODULE:
            info = offs[0]
    if info is None or not dc.is_pointer(info + 0x18):
        raise ModError("modules.bin: stairs attack module not found")
    exports = dc.q(info + 0x18)                                    # symbol-array {count, ids*}
    count, ids_ptr = dc.q(exports), dc.q(exports + 8)
    if dc.q(exports - 8) != sid64("symbol-array") or not dc.is_pointer(exports + 8) or count != len(CLONE_ID) \
            or dc.q(ids_ptr - 8) != ARRAY or sorted(dc.q(ids_ptr + 8 * i) for i in range(count)) != sorted(CLONE_ID):
        raise ModError("modules.bin: unexpected module symbol list")
    ids = sorted(list(CLONE_ID) + list(CLONE_ID.values()))
    dc.setq(exports + 8, dc.append(struct.pack("<%dQ" % (len(ids) + 1), ARRAY, *ids)) + 8)
    dc.setq(exports, len(ids))
    log.append("modules.bin: stairs module symbols %d -> %d" % (count, len(ids)))
    return dc.tobytes(), log


# ---- rescue shout ----------------------------------------------------------------------------------------
# In the original game every melee hit of Joel carried an event: if the enemy was grappling an ally, Joel
# shouted at him ("Let her go!", "Son of a bitch!", "Get off!"...), with the line set picked by the ally's
# gender. Part I still ships the lines and both dialogs, but nothing requests them when the player breaks
# a buddy struggle. The request is added to the two routines that run when a buddy grab ends (the one shared
# by the "enter" phases and the one shared by the struggle loops):
#     (when (and (or (character-in-unsynced-melee-attack-as-attacker? 'player)
#                    (character-in-melee-attack-as-attacker? 'player))
#                (npc-is-buddy? buddy))
#       (request-dialog (if (object-is-female? buddy) RESCUE_HER RESCUE_HIM) 'player buddy 0 0 0 0 0))
BUDDY_GRABS = "melee/buddy-standing/npc-vs-buddy-grabs"
RESCUE_HER = 0xB97E6C4AA3260A55         # Joel: "Let her go!", "Get off!", "Son of a bitch!", "Back off!", "Get back!"
RESCUE_HIM = 0xBAB45A9798FDC1FA         # the same set without "Let her go!"
STRUGGLE_BROKEN = 0xDBDFFA95C724D4AD    # event broadcast when a buddy struggle loop ends without a next phase
OP_INT, OP_LOADFN, OP_CALL, OP_GOTO, OP_IF, OP_IFNOT, OP_MOVE, OP_LOADSYM = 12, 21, 28, 45, 46, 47, 67, 74


def add_rescue_shout(dc, lam, after_call):
    """Insert the shout into script function `lam`, right after its only call to `after_call`."""
    code, syms = dc.q(lam), dc.q(lam + 8)
    rows = list(dc.instructions(lam))
    ins = [bytes(dc.b[code + 8 * i:code + 8 * i + 8]) for i, *_ in rows]
    if not (dc.is_pointer(lam) and dc.is_pointer(lam + 8)) or dc.q(lam + 0x30) >> 32 != len(ins):
        raise ModError("buddy grab routine with an unexpected header")
    nsym = max(a for _, op, _, a, _ in rows if op in SYM_OPS) + 1
    if any(dc.is_pointer(syms + 8 * k) for k in range(nsym)) or dc.q(lam + 0x18) != 4 * len(ins) + 4 * (nsym + 3):
        raise ModError("buddy grab routine with an unexpected symbol table")
    reg, calls = {}, []
    for i, op, dst, a, b2 in rows:
        if op in SYM_OPS:
            reg[dst] = dc.q(syms + 8 * a)
        elif op in MOVE_OPS:
            reg[dst] = reg.get(a)
        elif op in (27, 28):
            if reg.get(a) == sid64(after_call):
                calls.append(i)
            reg[dst] = None
    # r2 must be the copy of the buddy (second character argument); the call must be followed by a jump, so
    # no register is live there and the scratch registers below are free
    if len(calls) != 1 or ins[2][:4] != bytes([OP_MOVE, 2, ARG_BASE + 2, 0]) or ins[calls[0] + 1][0] != OP_GOTO:
        raise ModError("buddy grab routine with an unexpected shape")
    at = calls[0] + 1
    names = ("character-in-unsynced-melee-attack-as-attacker?", "character-in-melee-attack-as-attacker?", "player",
             "npc-is-buddy?", "object-is-female?", "request-dialog")
    new_syms = [dc.q(syms + 8 * k) for k in range(nsym)] + [sid64(n) for n in names] + [RESCUE_HER, RESCUE_HIM]
    s_unsynced, s_synced, s_player, s_buddy, s_female, s_dialog, s_her, s_him = range(nsym, nsym + 8)
    r, r2, args = 7, 8, list(range(9, 17))                # scratch registers; args[0..7] become the 8 arguments
    go, call, end = at + 10, at + 20, at + 37

    def i8(op, dst=0, a=0, b=0):
        return bytes([op, dst, a, b, 0, 0, 0, 0])

    def jump(op, target, cond=0):
        return i8(op, target & 0xFF, cond, target >> 8)

    block = [i8(OP_LOADFN, r, s_unsynced), i8(OP_LOADSYM, r2, s_player), i8(OP_MOVE, ARG_BASE, r2),
             i8(OP_CALL, r, r, 1), jump(OP_IF, go, r),
             i8(OP_LOADFN, r, s_synced), i8(OP_LOADSYM, r2, s_player), i8(OP_MOVE, ARG_BASE, r2),
             i8(OP_CALL, r, r, 1), jump(OP_IFNOT, end, r),
             i8(OP_LOADFN, r, s_buddy), i8(OP_MOVE, ARG_BASE, 2), i8(OP_CALL, r, r, 1), jump(OP_IFNOT, end, r),
             i8(OP_LOADFN, r, s_female), i8(OP_MOVE, ARG_BASE, 2), i8(OP_CALL, r, r, 1),
             i8(OP_LOADSYM, args[0], s_her), jump(OP_IF, call, r), i8(OP_LOADSYM, args[0], s_him),
             i8(OP_LOADFN, r, s_dialog), i8(OP_LOADSYM, args[1], s_player), i8(OP_MOVE, args[2], 2)]
    block += [i8(OP_INT, x, 0) for x in args[3:]]
    block += [i8(OP_MOVE, ARG_BASE + k, x) for k, x in enumerate(args)]
    block += [i8(OP_CALL, r, r, len(args))]
    if len(block) != end - at:
        raise ModError("internal error: rescue shout block")
    moved = []
    for x in ins:                                         # jumps past the insertion point move with the code
        if x[0] in (OP_GOTO, OP_IF, OP_IFNOT):
            target = x[1] | (x[3] << 8)
            if target >= at:
                x = jump(x[0], target + len(block), x[2])
        moved.append(x)
    new_ins = moved[:at] + block + moved[at:]
    dc.setq(lam, dc.append(b"".join(new_ins)))
    dc.setq(lam + 8, dc.append(struct.pack("<%dQ" % len(new_syms), *new_syms)))
    dc.setq(lam + 0x18, 4 * len(new_ins) + 4 * (len(new_syms) + 3))
    dc.setq(lam + 0x30, (len(new_ins) << 32) | (dc.q(lam + 0x30) & 0xFFFFFFFF))


def edit_buddy_grabs(data):
    dc = DCFile(data)
    enter, loop = [], []
    for lam in dc.lambdas():
        syms = dc.q(lam + 8)
        vals = {dc.q(syms + 8 * a) for _, op, _, a, _ in dc.instructions(lam) if op in SYM_OPS}
        if vals == {sid64("fact-remove"), sid64("stunned")}:
            enter.append(lam)
        elif {sid64("loop-valid"), sid64("buddy-low-health-state"), STRUGGLE_BROKEN, sid64("broadcast-event")} <= vals \
                and sid64("request-dialog") not in vals:
            loop.append(lam)
    if len(enter) != 1 or len(loop) != 1:
        raise ModError("buddy grab routines not found (%d enter, %d loop)" % (len(enter), len(loop)))
    add_rescue_shout(dc, enter[0], "fact-remove")
    add_rescue_shout(dc, loop[0], "broadcast-event")
    return dc.tobytes(), ["rescue shout: Joel shouts when he hits the enemy that is grabbing his companion"]


def build(files):
    """files: {relative path: bytes} of bin.psarc. Returns ({path: new bytes}, log)."""
    need = ("dc1/melee/t1x/stairs/joel-stairs-attacks.bin", "dc1/weapon-gameplay.bin", "dc1/melee/melee-lists.bin",
            "dc1/modules.bin", "dc1/" + BUDDY_GRABS + ".bin")
    for n in need:
        if n not in files:
            raise ModError("%s is missing from bin.psarc" % n)
    out, log = {}, []
    out[need[0]], lg = edit_stairs(files[need[0]])
    log += lg
    sizes = {STAIRS_MODULE: (len(files[need[0]]), len(out[need[0]]))}
    for path, module in ((need[1], "weapon-gameplay"), (need[2], "melee/melee-lists")):
        out[path], lg = edit_list(files[path], module)
        log += lg
        sizes[module] = (len(files[path]), len(out[path]))
    out[need[4]], lg = edit_buddy_grabs(files[need[4]])
    log += lg
    sizes[BUDDY_GRABS] = (len(files[need[4]]), len(out[need[4]]))
    out[need[3]], lg = edit_modules(files[need[3]], sizes)
    log += lg
    for path, data in out.items():                               # everything must still parse
        DCFile(data).tobytes()
    return out, log


# ==== install / uninstall ===============================================================================
def game_running():
    try:
        out = subprocess.run(["tasklist", "/NH"], capture_output=True, text=True,
                             creationflags=NO_WINDOW).stdout.lower()
    except OSError:
        return False
    return any(e in out for e in EXES)


def load_state(game):
    try:
        with open(game.state, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(game, state):
    with open(game.state, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def marker(game):
    try:
        with open(os.path.join(game.loose, MARKER), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_setup(game, need_closed=True):
    if struct.calcsize("P") != 8:
        raise ModError("64-bit Python is required")
    if not os.path.isfile(game.exe("tlou-i.exe")):
        raise GameNotFound("Could not find the game: tlou-i.exe is not in %s" % game.dir)
    if need_closed and game_running():
        raise ModError("the game is running; close it first")


def exe_original(path, state):
    """(unpatched bytes, True if the .original backup must be (re)written)."""
    backup = path + ".original"
    current = read(path)
    if os.path.exists(backup):
        original = read(backup)
        if sha(current) in (sha(original), state.get("exes", {}).get(os.path.basename(path))):
            return original, False
        # The executable changed behind our back (game update / file verification): it is the new original.
    try:
        plan(current)
    except ModError as e:
        raise ModError("%s is not the expected version or was modified by something else (%s)"
                       % (os.path.basename(path), e))
    return current, True


def install(game, log=print):
    check_setup(game)
    if not os.path.exists(game.oodle):
        raise ModError("oo2core_9_win64.dll not found in the game folder")
    state = load_state(game)
    # -- plan everything before writing anything
    exes = []
    for exe in EXES:
        path = game.exe(exe)
        if os.path.exists(path):
            original, new_backup = exe_original(path, state)
            edits = plan(original)
            exes.append((exe, path, original, new_backup, apply_edits(original, edits), edits))
    if os.path.exists(game.loose) and not marker(game):
        raise ModError("build\\pc\\main\\bin already exists and was not created by this mod (another mod?); "
                       "nothing was changed")
    source = game.archive if os.path.exists(game.archive) else game.original
    if not os.path.exists(source):
        raise ModError("neither build\\pc\\main\\bin.psarc nor bin.psarc.original was found")
    log("Reading %s ..." % os.path.basename(source))
    arc = Psarc(source, game.oodle)
    try:
        files = dict(arc.files())
    finally:
        arc.close()
    changed, lines = build(files)
    need = sum(len(changed.get(n, d)) for n, d in files.items()) + (64 << 20)
    free = shutil.disk_usage(game.main).free
    if free < need:
        raise ModError("not enough free space on the game drive: %d MB needed, %d MB free"
                       % (need >> 20, free >> 20))
    # -- write
    log("Extracting %d scripts to build\\pc\\main\\bin ..." % len(files))
    if os.path.exists(game.staging):
        shutil.rmtree(game.staging)
    for name, data in files.items():
        dest = os.path.join(game.staging, *name.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        write(dest, changed.get(name, data))
    with open(os.path.join(game.staging, MARKER), "w", encoding="utf-8") as f:
        json.dump({"mod": MOD, "version": VERSION, "files": len(files), "changed": sorted(changed),
                   "source_sha256": sha(read(source))}, f, indent=1)
    state.setdefault("exes", {})
    state["version"] = VERSION
    for exe, path, original, new_backup, patched, edits in exes:
        if new_backup:
            write(path + ".original", original)
        write(path, patched)
        state["exes"][exe] = sha(patched)
        log("%s: patched (backup: %s.original)" % (exe, exe))
        for off, old, new, desc in edits:
            log("   " + desc)
    save_state(game, state)
    if os.path.exists(game.loose):
        shutil.rmtree(game.loose)
    if source == game.archive:
        os.replace(game.archive, game.original)   # bin.psarc is the current file (also after a game update)
    os.rename(game.staging, game.loose)
    log("Scripts:")
    for line in lines:
        log("   " + line)
    log("%s %s INSTALLED." % (MOD, VERSION))


def uninstall(game, log=print):
    check_setup(game)
    state = load_state(game)
    if os.path.exists(game.staging):
        shutil.rmtree(game.staging)
    if os.path.exists(game.loose):
        if not marker(game):
            log("build\\pc\\main\\bin was not created by this mod: left untouched")
        elif not (os.path.exists(game.original) or os.path.exists(game.archive)):
            raise ModError("bin.psarc.original is missing, so the loose scripts were not deleted. "
                           "Use 'Verify integrity of game files' in Steam, then uninstall again")
        else:
            shutil.rmtree(game.loose)
            log("Loose scripts deleted (build\\pc\\main\\bin)")
    if os.path.exists(game.original):
        if os.path.exists(game.archive):
            os.remove(game.original)            # bin.psarc was already restored (update / file verification)
        else:
            os.replace(game.original, game.archive)
        log("bin.psarc restored")
    for exe in EXES:
        path = game.exe(exe)
        backup = path + ".original"
        if not os.path.exists(backup) or not os.path.exists(path):
            continue
        original, current = read(backup), read(path)
        if sha(current) == sha(original):
            os.remove(backup)
            log("%s: already original" % exe)
        elif sha(current) == state.get("exes", {}).get(exe):
            write(path, original)
            os.remove(backup)
            log("%s: restored" % exe)
        else:
            log("%s: changed since the install (game update?); left as is, backup kept as %s.original"
                % (exe, exe))
    if os.path.exists(game.state):
        os.remove(game.state)
    log("%s UNINSTALLED." % MOD)


def status(game):
    """(installed: bool, list of text lines)."""
    check_setup(game, need_closed=False)
    state = load_state(game)
    lines, patched = [], []
    for exe in EXES:
        path = game.exe(exe)
        if not os.path.exists(path):
            continue
        current = read(path)
        if sha(current) == state.get("exes", {}).get(exe):
            what = "patched by %s" % MOD
            patched.append(True)
        else:
            try:
                plan(current)
                what = "original"
            except ModError:
                what = "unknown version or modified by something else"
            patched.append(False)
        lines.append("%-13s %s" % (exe, what))
    m = marker(game)
    scripts = bool(m) and os.path.exists(game.original) and not os.path.exists(game.archive)
    if scripts:
        lines.append("scripts       installed (%d loose scripts, %d changed)" % (m["files"], len(m["changed"])))
    elif os.path.exists(game.archive) and not os.path.exists(game.loose):
        lines.append("scripts       original (bin.psarc)")
    else:
        lines.append("scripts       mixed state: bin.psarc=%s bin.psarc.original=%s bin folder=%s "
                     "(created by this mod: %s); install again to repair, or uninstall"
                     % (os.path.exists(game.archive), os.path.exists(game.original), os.path.exists(game.loose),
                        bool(m)))
    return scripts and all(patched), lines


def main(argv, out=None):
    """Command line: install | uninstall | status <game folder>, or --version. Returns the exit code."""
    def log(text):
        print(text, file=out or sys.stdout, flush=True)

    if len(argv) == 2 and argv[1].lower() in ("--version", "version"):
        log("%s %s" % (MOD, VERSION))
        return 0
    if len(argv) != 3 or argv[1].lower() not in ("install", "uninstall", "status"):
        log('usage: classic_melee_restored.py install | uninstall | status "<game folder>" | --version')
        return 2
    try:
        game = find_game(argv[2])
        cmd = argv[1].lower()
        if cmd == "install":
            install(game, log)
        elif cmd == "uninstall":
            uninstall(game, log)
        else:
            for line in status(game)[1]:
                log(line)
    except (ModError, GameNotFound) as e:
        log("ERROR: %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
