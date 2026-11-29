#!/usr/bin/env python3
# Fast VU1 generator ("timing-resolved"): for each program image it simulates the interpreter's timing model at
# generation time (VU1Interpreter::run: interlock stalls, Q/flag/clip pipelines, branch delay slots, VI branch
# hazard) along every path from each entry point, specialising code on the pipeline state, and emits straight
# C++ with no per-cycle bookkeeping. Register results are applied at issue (interlocks make that exact, as in
# run()); only Q, the MAC/clip flag pipelines, the branch-read hazard and XGKICK depend on timing, and those are
# resolved here. MAC flags are only computed for the instructions whose flags a flag read can actually see.
# Anything it does not handle makes it skip that program (the old compiled path then runs it).
#   gen2.py <out.inc> <dec_dir> <hash>:<entry,entry,...> [...]
import json, sys, struct

BRANCH = {0x20: 'B', 0x21: 'BAL', 0x28: 'IBEQ', 0x29: 'IBNE', 0x2c: 'IBLTZ', 0x2d: 'IBGTZ', 0x2e: 'IBLEZ', 0x2f: 'IBGEZ'}
PIPE_FDIV, PIPE_EFU, PIPE_XGKICK = 3, 4, 7
FMAC_LAT = 4


class Unsupported(Exception):
    pass


def up_code(w):
    op = w & 0x3f
    return op if op < 0x3c else ((w & 3) | ((w >> 4) & 0x7c))


def up_special(w):
    return (w & 0x3f) >= 0x3c


def up_is_nop(w):
    return up_special(w) and up_code(w) in (0x2f, 0x30)


def up_is_clip(w):
    return up_special(w) and up_code(w) == 0x1f


def up_fmac_kind(w):
    # mirrors vu1ops::fmacKind; plus OPMULA/OPMSUB, which also write MAC flags
    c = up_code(w)
    if not up_special(w):
        if c <= 0x0f or 0x18 <= c <= 0x1b or c in (0x1c, 0x1e, 0x2a, 0x20, 0x22, 0x28, 0x21, 0x23, 0x29, 0x24, 0x26, 0x2c, 0x25, 0x27, 0x2d):
            return 'fmac'
        if c == 0x2e:
            return 'op'
        return None
    if c <= 0x0f or 0x18 <= c <= 0x1b or c in (0x1c, 0x1e, 0x2a, 0x20, 0x22, 0x28, 0x21, 0x23, 0x29, 0x24, 0x26, 0x2c, 0x25, 0x27, 0x2d):
        return 'fmac'
    if c == 0x2e:
        return 'op'
    return None


def up_is_simple(w):
    op = w & 0x3f
    if op < 0x3c:
        return (0x10 <= op <= 0x17) or op in (0x1d, 0x1f, 0x2b, 0x2f)
    c = up_code(w)
    return 0x10 <= c <= 0x17 or c == 0x1d


def up_dest(w):
    return (w >> 21) & 0xf


def up_writes_acc(w):
    return up_special(w)  # the accumulator forms (ADDA/MADDA/MULA/OPMULA...) are the special encodings


def lo_op(w):
    return w >> 25


def lo_f2(w):
    return (w & 3) | ((w >> 4) & 0x7c)


def lo_kind(w):
    if w in (0, 0x8000033c):
        return 'nop'
    op = lo_op(w)
    if op in BRANCH:
        return 'branch'
    if op == 0x24:
        return 'jr'
    if op in (0x00, 0x04, 0x08, 0x09):
        return 'pure'           # LQ ILW IADDIU ISUBIU
    if op == 0x01:
        return 'SQ'
    if op == 0x05:
        return 'ISW'
    if op in (0x10, 0x12, 0x13, 0x1c):
        return 'clipread'       # FCEQ FCAND FCOR FCGET
    if op in (0x18, 0x1a, 0x1b):
        return 'macread'        # FMEQ FMAND FMOR
    if op != 0x40:
        raise Unsupported('lower op %x' % op)
    f = w & 0x3f
    if f in (0x30, 0x31, 0x32, 0x34, 0x35):
        return 'pure'           # IADD ISUB IADDI IAND IOR
    if f < 0x3c:
        raise Unsupported('lower funct %x' % f)
    f2 = lo_f2(w)
    if f2 == 0x30 and ((w >> 21) & 0xf) == 0:
        return 'nop'
    if f2 in (0x30, 0x31, 0x34, 0x36, 0x3c, 0x3d, 0x3e, 0x68, 0x69):
        return 'pure'           # MOVE MR32 LQI LQD MTIR MFIR ILWR XTOP XITOP
    if f2 in (0x35, 0x37):
        return 'SQID'           # SQI SQD
    if f2 == 0x3f:
        return 'ISWR'
    if f2 in (0x38, 0x39, 0x3a):
        return 'fdiv'
    if f2 == 0x3b:
        return 'nop'            # WAITQ: only its stall matters
    if f2 == 0x6c:
        return 'xgkick'
    raise Unsupported('lower funct2 %x' % f2)


class Prog:
    def __init__(self, h, entries, decdir):
        self.h = h
        self.entries = entries
        self.D = {}
        for line in open('%s/dec_%s.jsonl' % (decdir, h)):
            d = json.loads(line)
            self.D[d['pc']] = d


# ---------------------------------------------------------------------------------------------------------------
# Static pipeline state (all times relative to the current cycle; > 0 means still pending):
#   vf: {(reg, comp): rem}  vi: {reg: rem}  acc: {comp: rem}
#   fdiv: (rem, srcvar, dibitsvar) or None
#   flags: tuple of (rem, kind, var) in issue order; kind 'mac' (var None = not computed) or 'clip'
#   mac: committed MAC source var ('ENTRY' or a var or None=unknown/not computed)
#   bkp: (reg, var) VI branch hazard backup for the next pair
#   br: None | (target, condvar) branch pending after this (delay slot) pair
#   ebit: True while running the E-bit delay slot
# Each 'var' is a C++ local name; a pc can own several slots so a value still in flight is never overwritten.
# ---------------------------------------------------------------------------------------------------------------

def freeze(st):
    return (tuple(sorted((k, v) for k, v in st['vf'].items() if v > 0)),
            tuple(sorted((k, v) for k, v in st['vi'].items() if v > 0)),
            tuple(sorted((k, v) for k, v in st['acc'].items() if v > 0)),
            st['fdiv'], st['flags'], st['mac'], st['bkp'], st['br'], st['ebit'], st['kick'], tuple(sorted(st['links'].items())), st['pre'])


def thaw(key):
    vf, vi, acc, fdiv, flags, mac, bkp, br, ebit, kick, links, pre = key
    return {'vf': dict(vf), 'vi': dict(vi), 'acc': dict(acc), 'fdiv': fdiv, 'flags': flags, 'mac': mac,
            'bkp': bkp, 'br': br, 'ebit': ebit, 'kick': kick, 'links': dict(links), 'pre': pre}


EMPTY = freeze({'vf': {}, 'vi': {}, 'acc': {}, 'fdiv': None, 'flags': (), 'mac': 'ENTRY', 'bkp': None, 'br': None,
                'ebit': False, 'kick': False, 'links': {}, 'pre': None})


def lanes_of(mask):
    return [c for c in range(4) if mask & (8 >> c)]


class Gen:
    MAXNODES = 6000

    def __init__(self, prog):
        self.p = prog
        self.nodes = {}        # (pc, key) -> id
        self.order = []        # (id, pc, key)
        self.code = {}         # id -> list of C++ lines
        self.macvars = set()   # MAC snapshot vars that a flag read uses (need computing)
        self.decl = set()      # local declarations
        self.uses_kick = False
        self.effects = {}

    def node(self, pc, key):
        k = (pc, key)
        if k not in self.nodes:
            if len(self.nodes) >= self.MAXNODES:
                raise Unsupported('too many states')
            self.nodes[k] = len(self.nodes)
            self.order.append((self.nodes[k], pc, key))
        return self.nodes[k]

    def slotvar(self, prefix, pc, inflight):
        # first slot of this pc not used by a value still in flight (or committed and still readable)
        for s in range(8):
            v = '%s_%x_%d' % (prefix, pc, s)
            if v not in inflight:
                return v
        raise Unsupported('slots')

    def run(self):
        for e in self.p.entries:
            self.node(e, EMPTY)
        i = 0
        while i < len(self.order):
            nid, pc, key = self.order[i]
            self.code[nid] = self.step(nid, pc, key)
            i += 1

    # one pair at (pc, state)
    def step(self, nid, pc, key):
        D = self.p.D
        if pc not in D:
            raise Unsupported('pc out of range')
        d = D[pc]
        if d['U']['res'] or d['L']['res'] or d['d'] or d['t'] or d['m']:
            raise Unsupported('reserved/D/T/M bit at %x' % pc)
        st = thaw(key)
        U, L = d['U'], d['L']
        up, lo = d['up'], d['lo']
        iBit = bool(d['i'])
        lk = 'nop' if iBit else lo_kind(lo)
        out = []

        # ---- stall: same reads as run()'s pairReadyCycle ------------------------------------------------------
        stall = 0
        for u in (U, L):
            for reg, lanes in u['rd']:
                for c in lanes_of(lanes):
                    stall = max(stall, st['vf'].get((reg, c), 0))
            bits = u['vir'] & 0xfffe
            for r in range(16):
                if bits & (1 << r):
                    stall = max(stall, st['vi'].get(r, 0))
            for c in lanes_of(u['accr']):
                stall = max(stall, st['acc'].get(c, 0))
        if L['pipe'] == PIPE_FDIV and st['fdiv']:
            stall = max(stall, st['fdiv'][0])
        if L['wq'] and st['fdiv']:
            stall = max(stall, st['fdiv'][0])
        if L['pipe'] == PIPE_EFU or L['wp']:
            raise Unsupported('EFU')
        dyn = False
        if L['pipe'] == PIPE_XGKICK and st['kick']:
            # A transfer still running stalls XGKICK until it ends, a data-dependent time. Dispatch at run time to
            # a copy of this pair per stall length; past the longest pending latency everything has landed, so all
            # longer stalls share one state (with the real length counted in cyc).
            if st['pre'] is None:
                M = stall
                for t in ('vf', 'vi', 'acc'):
                    for v in st[t].values():
                        M = max(M, v)
                if st['fdiv']:
                    M = max(M, st['fdiv'][0])
                for f in st['flags']:
                    M = max(M, f[0])
                self.decl.add('uint64_t kst = 0;')
                out.append('kst = (kickEnd > cyc + %d) ? kickEnd - cyc : %d;' % (stall, stall))
                for v in range(stall, M):
                    st2 = dict(st); st2['pre'] = v
                    out.append('if (kst == %d) goto N%d;' % (v, self.node(pc, freeze(st2))))
                st2 = dict(st); st2['pre'] = M
                out.append('goto N%d;' % self.node(pc, freeze(st2)))
                return out
            stall = st['pre']
            dyn = True
        st['pre'] = None

        # ---- commits due by the issue cycle (advanceOneCycle commits at each boundary) -------------------------
        def advance(n, st, out):
            # flags are applied in ready order before the DIV result (commitReadyPipelines)
            flags = []
            for rem, kind, var in st['flags']:
                rem -= n
                if rem <= 0:
                    if kind == 'mac':
                        st['mac'] = var
                    else:
                        out.append('st.clip = %s;' % var)
                else:
                    flags.append((rem, kind, var))
            st['flags'] = tuple(flags)
            if st['fdiv']:
                rem, qv, dv = st['fdiv']
                rem -= n
                if rem <= 0:
                    out.append('st.q = %s; st.status = (st.status & 0xFCFu) | %s | (%s << 6);' % (qv, dv, dv))
                    st['fdiv'] = None
                else:
                    st['fdiv'] = (rem, qv, dv)
            for t in ('vf', 'vi', 'acc'):
                st[t] = {k: v - n for k, v in st[t].items() if v - n > 0}

        if stall:
            advance(stall, st, out)
        cycles = 'kst + 1' if dyn else stall + 1
        inflight = set()
        for _, _, var in st['flags']:
            if var:
                inflight.add(var)
        if st['fdiv']:
            inflight.add(st['fdiv'][1]); inflight.add(st['fdiv'][2])
        if st['mac'] and st['mac'] != 'ENTRY':
            inflight.add(st['mac'])

        # ---- the pair itself ---------------------------------------------------------------------------------
        bkp = st['bkp']
        st['bkp'] = None
        newbkp = None
        lo_lines = []
        newflags = []
        branch = None
        link_new = None
        if not iBit:
            lw = lo
            if lk == 'pure':
                lo_lines.append('Vu1Compiled::lowerFast<0x%08xu>(vu, vuData, dataSize, gs, memory, 0x%08xu);' % (lw, up))
            elif lk in ('SQ', 'ISW', 'SQID', 'ISWR'):
                lo_lines += self.emit_store(lw, lk)
            elif lk == 'clipread':
                op = lo_op(lw); imm24 = lw & 0xffffff
                if op == 0x10: lo_lines.append('st.vi[1] = ((st.clip & 0xFFFFFFu) == 0x%xu) ? 1 : 0;' % imm24)
                elif op == 0x12: lo_lines.append('st.vi[1] = ((st.clip & 0x%xu) != 0u) ? 1 : 0;' % imm24)
                elif op == 0x13: lo_lines.append('st.vi[1] = ((st.clip | 0x%xu) == 0xFFFFFFu) ? 1 : 0;' % imm24)
                else:
                    it = (lw >> 16) & 15
                    if it: lo_lines.append('st.vi[%d] = (int32_t)(st.clip & 0x0FFFu);' % it)
            elif lk == 'macread':
                op = lo_op(lw); it = (lw >> 16) & 15; is_ = (lw >> 11) & 15
                src = st['mac']
                if src is None:
                    raise Unsupported('MAC read of an uncomputed value')
                m = 'st.mac' if src == 'ENTRY' else src
                if src != 'ENTRY':
                    self.macvars.add(src)
                if it:
                    if op == 0x18: lo_lines.append('st.vi[%d] = ((%s & 0xFFFFu) == (uint32_t)(uint16_t)st.vi[%d]) ? 1 : 0;' % (it, m, is_))
                    elif op == 0x1a: lo_lines.append('st.vi[%d] = (int32_t)(%s & (uint32_t)(uint16_t)st.vi[%d]);' % (it, m, is_))
                    else: lo_lines.append('st.vi[%d] = (int32_t)(%s | (uint32_t)(uint16_t)st.vi[%d]);' % (it, m, is_))
            elif lk == 'fdiv':
                qv = self.slotvar('q', pc, inflight); dv = 'd' + qv[1:]
                self.decl.add('float %s = 0.0f;' % qv); self.decl.add('uint32_t %s = 0u;' % dv)
                lo_lines.append('Vu1Compiled::fx_fdiv<0x%08xu>(vu, %s, %s);' % (lw, qv, dv))
                lat = 13 if lo_f2(lw) == 0x3a else 7
                fd_new = (lat, qv, dv)
            elif lk == 'xgkick':
                self.uses_kick = True
                st['kick'] = True
                is_ = (lw >> 11) & 15
                lo_lines.append('kickEnd = cyc + %s + Vu1Compiled::fx_xgkick(vu, vuData, dataSize, gs, memory, (uint32_t)(uint16_t)st.vi[%d]);' % ('kst' if dyn else str(stall), is_))
            elif lk == 'branch':
                op = lo_op(lw); it = (lw >> 16) & 15; is_ = (lw >> 11) & 15
                imm11 = ((lw & 0x7ff) ^ 0x400) - 0x400
                target = (pc + 8 + imm11 * 8) & 0x3fff

                def rv(r):
                    if r == 0: return '0'
                    if bkp and bkp[0] == r: return '(int32_t)(int16_t)%s' % bkp[1]
                    return '(int32_t)(int16_t)st.vi[%d]' % r
                if op in (0x20, 0x21):
                    cond = 'true'
                    if op == 0x21 and it:
                        lo_lines.append('st.vi[%d] = %d;' % (it, (pc + 16) // 8))
                        link_new = (it, (pc + 16) // 8)
                elif op in (0x28, 0x29):
                    cond = '(%s %s %s)' % (rv(is_), '==' if op == 0x28 else '!=', rv(it))
                else:
                    cmp = {0x2c: '<', 0x2d: '>', 0x2e: '<=', 0x2f: '>='}[op]
                    cond = '(%s %s 0)' % (rv(is_), cmp)
                cv = 'br_%d' % nid
                # run() leaves branchTarget holding the last taken branch's target (branchPending is cleared)
                if cond == 'true':
                    lo_lines.append('st.branchTarget = 0x%xu;' % target)
                    branch = (target, None)
                else:
                    self.decl.add('bool %s = false;' % cv)
                    lo_lines.append('%s = %s;' % (cv, cond))
                    lo_lines.append('if (%s) st.branchTarget = 0x%xu;' % (cv, target))
                    branch = (target, cv)
            elif lk == 'jr':
                is_ = (lw >> 11) & 15
                if bkp and bkp[0] == is_:
                    raise Unsupported('JR through the branch hazard')
                if is_ not in st['links']:
                    raise Unsupported('JR to an unknown address')
                target = (st['links'][is_] * 8) & 0x3fff
                lo_lines.append('st.branchTarget = 0x%xu;' % target)
                branch = (target, None)
            elif lk != 'nop':
                raise Unsupported(lk)
            if lk != 'fdiv':
                fd_new = None
            # VI write for the branch hazard / 16-bit wrap (run() does both after the pair)
            viw = L['viw'] & 0xfffe
            wvi = None
            for r in range(16):
                if viw & (1 << r):
                    wvi = r
            if wvi is not None and L['dbr']:
                bv = 'vb_%d' % nid
                self.decl.add('int32_t %s = 0;' % bv)
                lo_lines.insert(0, '%s = st.vi[%d];' % (bv, wvi))
                newbkp = (wvi, bv)
            if wvi is not None:
                lo_lines.append('st.vi[%d] = (int16_t)st.vi[%d];' % (wvi, wvi))
        else:
            fd_new = None

        # upper
        up_lines = []
        kind = up_fmac_kind(up)
        if up_is_nop(up):
            pass
        elif up_is_clip(up):
            cvar = self.slotvar('c', pc, inflight)
            self.decl.add('uint32_t %s = 0u;' % cvar)
            up_lines.append('%s = Vu1Compiled::fx_clip<0x%08xu>(vu);' % (cvar, up))
            newflags.append((FMAC_LAT, 'clip', cvar))
        elif kind and up_dest(up) != 0:
            # '@UP': resolved at emission; when a flag read can see this instruction's MAC it runs through the
            # interpreter's own code with flags on (the flags come from the operation, not from the destination,
            # which for fd = vf0 is never written)
            mvar = self.slotvar('m', pc, inflight)
            up_lines.append('@UP %d 0x%08x %s %s' % (nid, up, kind, mvar))
            newflags.append((FMAC_LAT, 'mac', mvar))
        elif up_is_simple(up):
            up_lines.append('Vu1Compiled::upperSimple<0x%08xu>(vu);' % up)
        elif kind:
            pass  # FMAC with no lanes: no result and no flags (updateFmacFlags returns for dest 0)
        else:
            raise Unsupported('upper %08x' % up)

        # run() puts vf0 back to (0,0,0,1) after every pair: needed wherever this pair can have written it
        # (results thrown away into vf0, e.g. OPMSUB for a culling sign test)
        writes_vf0 = False
        if not up_is_nop(up) and not up_is_clip(up) and up_dest(up):
            if up_special(up):
                if 0x10 <= up_code(up) <= 0x17 or up_code(up) == 0x1d:   # ITOF/FTOI/ABS write ft
                    writes_vf0 = ((up >> 16) & 31) == 0
            else:
                writes_vf0 = ((up >> 6) & 31) == 0
        if not iBit and lk == 'pure' and ((lo >> 21) & 15):
            op = lo_op(lo)
            if op == 0x00 or (op == 0x40 and (lo & 0x3f) >= 0x3c and lo_f2(lo) in (0x30, 0x31, 0x34, 0x36, 0x3d)):
                writes_vf0 = writes_vf0 or ((lo >> 16) & 31) == 0
        if iBit:
            out += up_lines
            f = struct.unpack('<f', struct.pack('<I', lo))[0]
            out.append('{ uint32_t b = 0x%08xu; float f; std::memcpy(&f, &b, 4); st.i = vu.normalizeOperand(f); }' % lo)
        elif d['shadow']:
            r = d['shadow']
            out.append('{ float o[4], n[4]; std::memcpy(o, st.vf[%d], 16);' % r)
            out += ['  ' + x for x in up_lines]
            out.append('  std::memcpy(n, st.vf[%d], 16); std::memcpy(st.vf[%d], o, 16);' % (r, r))
            out += ['  ' + x for x in lo_lines]
            out.append('  std::memcpy(st.vf[%d], n, 16); }' % r)
        else:
            out += up_lines + lo_lines

        # MAC snapshot placeholders (filled in when the variable turns out to be read)
        flags_after = list(st['flags'])
        for f in newflags:
            flags_after.append(f)
        st['flags'] = tuple(flags_after)
        if fd_new:
            st['fdiv'] = fd_new

        if writes_vf0:
            out.append('st.vf[0][0] = 0.0f; st.vf[0][1] = 0.0f; st.vf[0][2] = 0.0f; st.vf[0][3] = 1.0f;')
        # scoreboard writes (markPairWrites)
        lw_ = L['wr']
        if lw_[0] != 0 and d['supp'] != lw_[0]:
            lat = L['vflat'] or L['lat']
            for c in lanes_of(lw_[1]):
                st['vf'][(lw_[0], c)] = lat
        uw = U['wr']
        if uw[0] != 0:
            lat = U['vflat'] or U['lat']
            for c in lanes_of(uw[1]):
                st['vf'][(uw[0], c)] = lat
        for r in range(1, 16):
            if L['viw'] & (1 << r):
                st['vi'][r] = L['vilat'] or L['lat']
                st['links'].pop(r, None)
        if link_new:
            st['links'][link_new[0]] = link_new[1]
        for c in lanes_of(U['accw']):
            st['acc'][c] = 1
        st['bkp'] = newbkp

        self.effects[nid] = self.clean_effects(up, None if iBit else lo, lk)
        # ---- control flow ------------------------------------------------------------------------------------
        succ = []
        pending_br = st['br']
        st['br'] = None
        ending = st['ebit']
        if d['e']:
            if pending_br or branch:
                raise Unsupported('E-bit with branch')
            st['ebit'] = True
        if branch:
            if pending_br or ending:
                raise Unsupported('branch in delay slot')
            st['br'] = branch
        out.append('cyc += %s;' % cycles)
        # advanceOneCycle after the pair
        advance(1, st, out)
        nxt = (pc + 8) & 0x3fff
        if ending:
            out += self.emit_end(pc, st)
            return out
        key2 = freeze(st)
        if pending_br:
            target, cv = pending_br
            st2 = thaw(key2)
            if cv is None:
                out.append('goto N%d;' % self.node(target, key2))
            else:
                out.append('if (%s) goto N%d;' % (cv, self.node(target, key2)))
                out.append('goto N%d;' % self.node(nxt, key2))
        else:
            out.append('goto N%d;' % self.node(nxt, key2))
        return out

    # ---- clean-register analysis ---------------------------------------------------------------------------
    # A register is "clean" when normalizeOperand() would leave all four lanes unchanged (no denormal, no
    # exponent 255). FMAC results, ITOF results, Q and I always are; loads and FTOI results may not be.
    # Effects are applied in pair order: upper first, then lower (the shadow case only delays what the lower
    # instruction reads, and it reads nothing the FMAC template normalises).
    def clean_effects(self, up, lo, lk):
        eff = []
        dest = up_dest(up)
        if not up_is_nop(up) and not up_is_clip(up) and dest:
            kind = up_fmac_kind(up)
            reg = 'acc' if up_writes_acc(up) else (up >> 6) & 31
            if up_special(up) and 0x14 <= up_code(up) <= 0x17:        # FTOI: integer bits
                eff.append(('dirty', (up >> 16) & 31))
            elif up_special(up) and 0x10 <= up_code(up) <= 0x13:      # ITOF
                eff.append(('clean', (up >> 16) & 31, dest))
            elif up_special(up) and up_code(up) == 0x1d:              # ABS
                eff.append(('copy', (up >> 16) & 31, (up >> 11) & 31, dest))
            elif kind:
                eff.append(('clean', reg, dest))
            elif up_is_simple(up):                                    # MAX/MINI: one of the operands
                op = up & 0x3f
                srcs = [(up >> 11) & 31]
                if not (op in (0x1d, 0x1f)):                          # MAXi/MINIi use I (clean)
                    srcs.append((up >> 16) & 31)
                eff.append(('min', (up >> 6) & 31, srcs, dest))
            else:
                eff.append(('dirty', reg))
        if lo is not None and lk == 'pure':
            op = lo_op(lo); ft = (lo >> 16) & 31; fs = (lo >> 11) & 31; ldest = (lo >> 21) & 15
            if op == 0x00:
                eff.append(('dirty', ft))
            elif op == 0x40 and (lo & 0x3f) >= 0x3c:
                f2 = lo_f2(lo)
                if f2 in (0x34, 0x36, 0x3d):                          # LQI LQD MFIR
                    eff.append(('dirty', ft))
                elif f2 in (0x30, 0x31) and ldest:                    # MOVE MR32
                    eff.append(('copy', ft, fs, 15 if f2 == 0x31 and ldest != 15 else ldest))
        return eff

    def analyse_clean(self):
        import re
        succ = {nid: [int(m) for l in self.code[nid] for m in re.findall(r'goto N(\d+);', l)] for nid, _, _ in self.order}
        ALL = frozenset(list(range(32)) + ['acc'])
        cin = {nid: ALL for nid, _, _ in self.order}
        entry_ids = [self.nodes[(e, EMPTY)] for e in self.p.entries]
        for e in entry_ids:
            cin[e] = frozenset([0])
        def apply(nid, c):
            c = set(c)
            for e in self.effects.get(nid, []):
                if e[0] == 'dirty':
                    c.discard(e[1])
                elif e[0] == 'clean':
                    reg, dest = e[1], e[2]
                    if dest == 15:
                        c.add(reg)
                elif e[0] == 'copy':
                    dst, src, dest = e[1], e[2], e[3]
                    if src in c and (dest == 15 or dst in c):
                        c.add(dst)
                    else:
                        c.discard(dst)
                elif e[0] == 'min':
                    dst, srcs, dest = e[1], e[2], e[3]
                    if all(x in c for x in srcs) and (dest == 15 or dst in c):
                        c.add(dst)
                    else:
                        c.discard(dst)
            c.add(0)
            return frozenset(c)
        changed = True
        while changed:
            changed = False
            for nid, pc, key in self.order:
                out = apply(nid, cin[nid])
                for s in succ[nid]:
                    new = cin[s] & out
                    if new != cin[s]:
                        if s in entry_ids:
                            new = new & frozenset([0])
                        if new != cin[s]:
                            cin[s] = new; changed = True
        self.clean_in = cin

    def emit_store(self, lw, lk):
        dest = (lw >> 21) & 15
        imm11 = ((lw & 0x7ff) ^ 0x400) - 0x400
        vfS = (lw >> 11) & 31
        viT = (lw >> 16) & 15
        viS = (lw >> 11) & 15
        L = []
        if lk == 'SQ':
            L.append('Vu1Compiled::fx_sq<%d>(vuData, dataSize, ((uint32_t)(int32_t)(st.vi[%d] + (%d))) * 16u, st.vf[%d]);' % (dest, viT, imm11, vfS))
        elif lk == 'ISW':
            L.append('Vu1Compiled::fx_sw<%d>(vuData, dataSize, ((uint32_t)(int32_t)(st.vi[%d] + (%d))) * 16u, st.vi[%d]);' % (dest, viS, imm11, viT))
        elif lk == 'ISWR':
            L.append('Vu1Compiled::fx_sw<%d>(vuData, dataSize, ((uint32_t)(uint16_t)st.vi[%d]) * 16u, st.vi[%d]);' % (dest, viS, viT))
        else:
            f2 = lo_f2(lw)
            if f2 == 0x37 and viT:
                L.append('st.vi[%d] = (int16_t)(st.vi[%d] - 1);' % (viT, viT))
            L.append('Vu1Compiled::fx_sq<%d>(vuData, dataSize, ((uint32_t)(uint16_t)st.vi[%d]) * 16u, st.vf[%d]);' % (dest, viT, vfS))
            if f2 == 0x35 and viT:
                L.append('st.vi[%d] = (int16_t)(st.vi[%d] + 1);' % (viT, viT))
        return L

    def emit_end(self, pc, st):
        # run(): programEnded -> flushPipelines(): every pending result lands, then the time it took
        out = []
        drain = 0
        for rem, kind, var in st['flags']:
            drain = max(drain, rem)
            if kind == 'mac':
                st['mac'] = var
            else:
                out.append('st.clip = %s;' % var)
        if st['fdiv']:
            rem, qv, dv = st['fdiv']
            drain = max(drain, rem)
            out.append('st.q = %s; st.status = (st.status & 0xFCFu) | %s | (%s << 6);' % (qv, dv, dv))
        if st['mac'] not in ('ENTRY', None):
            self.macvars.add(st['mac'])
            out.append('st.mac = %s;' % st['mac'])
        out.append('cyc += %d;' % drain)
        if st['kick']:
            out.append('if (kickEnd > cyc) cyc = kickEnd;')
        out.append('st.pc = 0x%xu;' % ((pc + 8) & 0x3fff))
        out.append('goto done;')
        return out

    def emit(self, index):
        self.analyse_clean()
        L = []
        L.append('// fast program %s (%d states)' % (self.p.h, len(self.nodes)))
        L.append('template <>\nbool Vu1Compiled::fast<%d>(VU1Interpreter &vu, uint8_t *vuData, uint32_t dataSize, GS &gs, PS2Memory *memory)\n{' % index)
        L.append('    VU1State &st = vu.m_state;')
        L.append('    uint64_t cyc = 0;')
        if self.uses_kick:
            L.append('    uint64_t kickEnd = 0;')
        for dcl in sorted(self.decl):
            L.append('    ' + dcl)
        for mv in sorted(self.macvars):
            L.append('    uint32_t %s = 0u;' % mv)
        L.append('    (void)gs; (void)memory; (void)vuData; (void)dataSize;')
        L.append('    switch (st.pc)\n    {')
        for e in self.p.entries:
            L.append('    case 0x%xu: goto N%d;' % (e, self.nodes[(e, EMPTY)]))
        L.append('    default: return false;\n    }')
        for nid, pc, key in self.order:
            L.append('N%d: // %04x' % (nid, pc))
            for line in self.code[nid]:
                if line.lstrip().startswith('@UP '):
                    ind = '    ' + (line[:len(line) - len(line.lstrip())])
                    _, n, w, kind, mv = line.split()
                    if mv in self.macvars:
                        L.append('%s%s = Vu1Compiled::fx_upper_mac<%su>(vu);' % (ind, mv, w))
                        continue
                    if kind != 'fmac':
                        L.append('%svu.execUpper(%su);' % (ind, w))
                        continue
                    line = line[:len(line) - len(line.lstrip())] + '@FMAC %s %s' % (n, w)
                if line.startswith('@FMAC ') or line.startswith('  @FMAC '):
                    ind = '    ' + (line[:len(line) - len(line.lstrip())])
                    _, n, w = line.split()
                    w = int(w, 16); c = self.clean_in[int(n)]
                    fs = (w >> 11) & 31; ft = (w >> 16) & 31
                    src = 'vec' if (not up_special(w) and up_code(w) in (0x28, 0x29, 0x2a, 0x2c, 0x2d)) or (up_special(w) and up_code(w) in (0x28, 0x29, 0x2a, 0x2c, 0x2d)) else None
                    code = up_code(w)
                    qi = (not up_special(w) and code in (0x1c, 0x1e, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27)) or (up_special(w) and code in (0x1c, 0x1e, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27))
                    ns = 'false' if fs in c else 'true'
                    nt = 'false' if (qi or ft in c) else 'true'
                    na = 'false' if 'acc' in c else 'true'
                    L.append('%sVu1Compiled::fx_fmac<0x%08xu, %s, %s, %s>(vu);' % (ind, w, ns, nt, na))
                    continue
                L.append('    ' + line)
        L.append('done:')
        L.append('    vu.m_cycle += cyc;\n    st.cycles = vu.m_cycle;\n    st.vf[0][0] = 0.0f; st.vf[0][1] = 0.0f; st.vf[0][2] = 0.0f; st.vf[0][3] = 1.0f; st.vi[0] = 0;')
        L.append('    return true;\n}\n')
        return '\n'.join(L)


def main():
    out = sys.argv[1]
    decdir = sys.argv[2]
    parts = []
    table = []
    idx = 0
    for spec in sys.argv[3:]:
        h, ents = spec.split(':')
        prog = Prog(h, [int(x, 16) for x in ents.split(',')], decdir)
        g = Gen(prog)
        try:
            g.run()
        except Unsupported as e:
            sys.stderr.write('%s: skipped (%s)\n' % (h, e))
            continue
        parts.append(g.emit(idx))
        table.append('    {0x%sull, &Vu1Compiled::fast<%d>},' % (h, idx))
        sys.stderr.write('%s: %d states, %d MAC snapshots\n' % (h, len(g.nodes), len(g.macvars)))
        idx += 1
    with open(out, 'w') as f:
        f.write('// Generated by vu1rig/gen2.py - timing-resolved VU1 programs. Do not edit.\n')
        f.write('\n'.join(parts))
        f.write('\nconst Vu1Compiled::FastEntry Vu1Compiled::kFast[] = {\n%s\n    {0ull, nullptr}};\n' % '\n'.join(table))


if __name__ == '__main__':
    main()
