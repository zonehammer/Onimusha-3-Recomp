// Dumps the interpreter's own decode of every pair of a program image (latencies, reads, writes) as JSON lines.
#include "runtime/ps2_vu1.h"
#include "runtime/ps2_memory.h"
#include "runtime/gs/gs_frontend.h"
#include <cstdio>
#include <vector>
#include <string>
struct Vu1CompiledGen {
  static void dump(const char*path){
    std::vector<uint8_t> code(16384); FILE*f=fopen(path,"rb"); fread(code.data(),1,16384,f); fclose(f);
    VU1Interpreter vu;
    for(uint32_t pc=0;pc<16384;pc+=8){
      auto d=vu.decodeInstructionPair(code.data(),pc);
      auto U=[&](const VU1Interpreter::InstructionUsage&u){
        std::string s="{\"rd\":[";
        for(uint32_t i=0;i<u.vfReadCount;i++){ if(i) s+=","; s+="["+std::to_string(u.vfRead[i].reg)+","+std::to_string(u.vfRead[i].lanes)+"]"; }
        s+="],\"wr\":["+std::to_string(u.vfWrite.reg)+","+std::to_string(u.vfWrite.lanes)+"]";
        s+=",\"vir\":"+std::to_string(u.viRead)+",\"viw\":"+std::to_string(u.viWrite)+",\"accr\":"+std::to_string(u.accRead)+",\"accw\":"+std::to_string(u.accWrite);
        s+=",\"lat\":"+std::to_string(u.latency)+",\"vflat\":"+std::to_string(u.vfLatency)+",\"vilat\":"+std::to_string(u.viLatency)+",\"pipe\":"+std::to_string((int)u.pipeline);
        s+=",\"wq\":"+std::to_string(u.waitQ)+",\"wp\":"+std::to_string(u.waitP)+",\"rclip\":"+std::to_string(u.readsClip)+",\"wclip\":"+std::to_string(u.writesClip)+",\"dbr\":"+std::to_string(u.delaysNextBranchRead)+",\"res\":"+std::to_string(u.reserved)+"}";
        return s;};
      printf("{\"pc\":%u,\"lo\":%u,\"up\":%u,\"i\":%d,\"e\":%d,\"m\":%d,\"d\":%d,\"t\":%d,\"shadow\":%d,\"supp\":%d,\"U\":%s,\"L\":%s}\n",pc,d.lower,d.upper,d.iBit,d.eBit,d.mBit,d.dBit,d.tBit,d.upperVfShadowReg,d.suppressedLowerVf,U(d.upperUsage).c_str(),U(d.lowerUsage).c_str());
    }
  }
};
int main(int c,char**v){ Vu1CompiledGen::dump(v[1]); }
