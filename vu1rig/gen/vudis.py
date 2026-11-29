import struct,json,sys,collections
BC='xyzw'
def dest(w): d=(w>>21)&15; return ''.join(c for i,c in enumerate('xyzw') if d&(8>>i))
UP={**{i:'ADD'+BC[i] for i in range(4)},**{4+i:'SUB'+BC[i] for i in range(4)},**{8+i:'MADD'+BC[i] for i in range(4)},**{12+i:'MSUB'+BC[i] for i in range(4)},
    **{16+i:'MAX'+BC[i] for i in range(4)},**{20+i:'MINI'+BC[i] for i in range(4)},**{24+i:'MUL'+BC[i] for i in range(4)},
    0x1c:'MULq',0x1d:'MAXi',0x1e:'MULi',0x1f:'MINIi',0x20:'ADDq',0x21:'MADDq',0x22:'ADDi',0x23:'MADDi',0x24:'SUBq',0x25:'MSUBq',0x26:'SUBi',0x27:'MSUBi',
    0x28:'ADD',0x29:'MADD',0x2a:'MUL',0x2b:'MAX',0x2c:'SUB',0x2d:'MSUB',0x2e:'OPMSUB',0x2f:'MINI'}
US={**{i:'ADDA'+BC[i] for i in range(4)},**{4+i:'SUBA'+BC[i] for i in range(4)},**{8+i:'MADDA'+BC[i] for i in range(4)},**{12+i:'MSUBA'+BC[i] for i in range(4)},
    0x10:'ITOF0',0x11:'ITOF4',0x12:'ITOF12',0x13:'ITOF15',0x14:'FTOI0',0x15:'FTOI4',0x16:'FTOI12',0x17:'FTOI15',**{0x18+i:'MULA'+BC[i] for i in range(4)},
    0x1c:'MULAq',0x1d:'ABS',0x1e:'MULAi',0x1f:'CLIP',0x20:'ADDAq',0x21:'MADDAq',0x22:'ADDAi',0x23:'MADDAi',0x24:'SUBAq',0x25:'MSUBAq',0x26:'SUBAi',0x27:'MSUBAi',
    0x28:'ADDA',0x29:'MADDA',0x2a:'MULA',0x2c:'SUBA',0x2d:'MSUBA',0x2e:'OPMULA',0x2f:'NOP',0x30:'NOP'}
LO={0:'LQ',1:'SQ',4:'ILW',5:'ISW',8:'IADDIU',9:'ISUBIU',0x10:'FCEQ',0x11:'FCSET',0x12:'FCAND',0x13:'FCOR',0x14:'FSEQ',0x15:'FSSET',0x16:'FSAND',0x17:'FSOR',
    0x18:'FMEQ',0x1a:'FMAND',0x1b:'FMOR',0x1c:'FCGET',0x20:'B',0x21:'BAL',0x24:'JR',0x25:'JALR',0x28:'IBEQ',0x29:'IBNE',0x2c:'IBLTZ',0x2d:'IBGTZ',0x2e:'IBLEZ',0x2f:'IBGEZ'}
LS={0x30:'IADD',0x31:'ISUB',0x32:'IADDI',0x34:'IAND',0x35:'IOR',0x38:'VCALLMS',0x39:'VCALLMSR'}
L2={0x30:'MOVE',0x31:'MR32',0x34:'LQI',0x35:'SQI',0x36:'LQD',0x37:'SQD',0x38:'DIV',0x39:'SQRT',0x3a:'RSQRT',0x3b:'WAITQ',0x3c:'MTIR',0x3d:'MFIR',0x3e:'ILWR',0x3f:'ISWR',
    0x40:'RNEXT',0x41:'RGET',0x42:'RINIT',0x43:'RXOR',0x64:'MFP',0x68:'XTOP',0x69:'XITOP',0x6c:'XGKICK',0x70:'ESADD',0x71:'ERSADD',0x72:'ELENG',0x73:'ERLENG',
    0x74:'EATANxy',0x75:'EATANxz',0x76:'ESUM',0x78:'ESQRT',0x79:'ERSQRT',0x7a:'ERCPR',0x7b:'WAITP',0x7c:'ESIN',0x7d:'EATAN',0x7e:'EEXP'}
def upname(w):
    op=w&0x3f
    if op<0x3c: return UP.get(op,'?u%x'%op)
    return US.get((w&3)|((w>>4)&0x7c),'?us%x'%((w&3)|((w>>4)&0x7c)))
def loname(w):
    op=w>>25
    if op!=0x40: return LO.get(op,'?l%x'%op)
    f=w&0x3f
    if f<0x3c: return LS.get(f,'?ls%x'%f)
    return L2.get((w&3)|((w>>4)&0x7c),'?l2')
def updis(w):
    n=upname(w); ft=(w>>16)&31;fs=(w>>11)&31;fd=(w>>6)&31
    if n=='NOP': return 'nop'
    return '%s.%s fd%d fs%d ft%d'%(n,dest(w),fd,fs,ft)
def lodis(w,pc):
    n=loname(w); it=(w>>16)&31;is_=(w>>11)&31;imm11=((w&0x7ff)^0x400)-0x400;imm15=(w&0x7ff)|((w>>10)&0x7800)
    if n in('B','BAL','IBEQ','IBNE','IBLTZ','IBGTZ','IBLEZ','IBGEZ'): return '%s it%d is%d ->%x'%(n,it,is_,(pc+8+imm11*8)&0x3fff)
    if n in('LQ','SQ','ILW','ISW'): return '%s.%s t%d s%d %d'%(n,dest(w),it,is_,imm11)
    if n in('IADDIU','ISUBIU'): return '%s it%d is%d %d'%(n,it,is_,imm15)
    if n=='MOVE' and ((w>>21)&15)==0: return 'nop'
    return '%s.%s t%d s%d (%08x)'%(n,dest(w),it,is_,w)
def load(h):
    D={}
    for l in open('dec_%s.jsonl'%h): d=json.loads(l); D[d['pc']]=d
    return D
def reach(D,entries):
    BR=('B','BAL','IBEQ','IBNE','IBLTZ','IBGTZ','IBLEZ','IBGEZ')
    seen=set();work=list(entries)
    while work:
        pc=work.pop()
        while 0<=pc<16384 and pc not in seen:
            seen.add(pc); d=D[pc]; n='' if d['i'] else loname(d['lo'])
            if n in BR:
                imm11=((d['lo']&0x7ff)^0x400)-0x400; work.append((pc+8+imm11*8)&0x3fff)
                if n in ('B','BAL'): seen.add(pc+8); break
            if n in ('JR','JALR'): seen.add(pc+8); break
            if d['e']: seen.add(pc+8); work.append(pc+16); break
            pc+=8
    return sorted(seen)
if __name__=='__main__':
    h=sys.argv[1]; entries=[int(x,16) for x in sys.argv[2].split(',')]
    D=load(h); R=reach(D,entries)
    if len(sys.argv)>3:
        for pc in R:
            d=D[pc]; lo='LOI %g'%struct.unpack('<f',struct.pack('<I',d['lo']))[0] if d['i'] else lodis(d['lo'],pc)
            print('%04x %s%s%s  %-28s | %s'%(pc,'I' if d['i'] else ' ','E' if d['e'] else ' ','M' if d['m'] else ' ',updis(d['up']),lo))
    else:
        c=collections.Counter()
        for pc in R:
            d=D[pc]; c['U:'+upname(d['up'])]+=1
            if not d['i']: c['L:'+loname(d['lo'])]+=1
        print(h,len(R),'pairs'); print(sorted(c.items()))
