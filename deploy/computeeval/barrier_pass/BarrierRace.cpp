// barrier-race: flag shared-memory reads that can see another thread's write
// with no barrier in between, from device LLVM IR alone (no GPU, no test run).
//
//   opt -load-pass-plugin=BarrierRace.so -passes='barrier-race' -disable-output kernel.ll
//
// Output: one JSON object per line on stdout ("finding", "kernel", "module" records).
//
// Method, per kernel (functions with the ptx_kernel calling convention or a
// !nvvm.annotations "kernel" entry):
//
//  1. Shared accesses: loads, stores, atomics and memory intrinsics whose pointer is in
//     addrspace(3), or whose underlying object is an addrspace(3) global reached through
//     addrspacecasts (every `extern __shared__` array is the same dynamic buffer); inline asm
//     whose opcode reads or writes shared memory (ld.shared, ldmatrix, st.shared, stmatrix,
//     cp.async, atom/red.shared) counts as an access to the whole array its address operand
//     is derived from (through integer arithmetic and cvta).
//  2. Barrier intervals: a forward dataflow over the CFG gives every access the set of
//     interval starts (kernel entry or a barrier) it is reachable from without crossing
//     another barrier, loop back edges included. Barriers: any llvm.nvvm.barrier* /
//     llvm.nvvm.bar.* intrinsic (__syncthreads, cg block.sync, named barriers, __syncwarp's
//     bar.warp.sync), barrier inline asm, and calls to defined functions that contain one.
//  3. Two accesses can run at the same time in different threads when they share an interval
//     start and either one reaches the other with no barrier in between, or the threads part
//     ways at a branch whose condition differs between threads (all threads of a block take a
//     thread-uniform branch the same way).
//  4. Per such pair (shared read R, shared write W) that may alias (atomic vs atomic
//     excluded), ScalarEvolution compares the two byte offsets (extensions and constant
//     factors distributed, assuming index arithmetic does not wrap). The pair is cleared when
//       - the same thread-indexed expression: each thread reads its own write;
//       - a constant difference, and no other thread's element (a multiple of the thread
//         stride away) overlaps the read;
//       - the byte ranges the two can touch, over the threads their threadIdx.x guards admit
//         (threadIdx.x < blockDim.x always) and over loop trip counts, do not intersect;
//       - one side runs in a single thread and only that thread's element meets it;
//       - both are threadIdx.x plus multiples of blockDim.x with the same stride (block-stride);
//       - bitonic partners: s[t] and s[t ^ j] under (t ^ j) > t.
//     If the two may come from different iterations of a loop that can go round with no
//     barrier, only the rules that hold for any two iterations are used. Anything else is
//     flagged with the reason.
//
// Limits (see deploy/computeeval/README.md): data-dependent indices are compared as
// expressions, __syncwarp counts as a barrier, code it cannot see (cuBLAS/cuDNN kernels,
// separately compiled device functions) is not analysed, and write-write races are not
// reported.

#include "llvm/ADT/BitVector.h"
#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/DenseSet.h"
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/ADT/StringRef.h"
#include "llvm/Analysis/LoopInfo.h"
#include "llvm/Analysis/ScalarEvolution.h"
#include "llvm/Analysis/ScalarEvolutionExpressions.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/Config/llvm-config.h"
#include "llvm/Demangle/Demangle.h"
#include "llvm/IR/CFG.h"
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/InlineAsm.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PassManager.h"
#include "llvm/IR/PatternMatch.h"
#include "llvm/Passes/PassBuilder.h"
#if __has_include("llvm/Plugins/PassPlugin.h")  // LLVM 23+
#include "llvm/Plugins/PassPlugin.h"
#else
#include "llvm/Passes/PassPlugin.h"
#endif
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/raw_ostream.h"

#include <functional>
#include <optional>
#include <numeric>
#include <set>
#include <string>

using namespace llvm;

namespace {

constexpr unsigned kSharedAS = 3;

static cl::opt<bool> DebugOut("barrier-race-debug", cl::init(false),
                              cl::desc("add the compared offsets and thread ranges to each finding"));

std::string str(const SCEV *S) {
  if (!S) return "-";
  std::string Out;
  raw_string_ostream OS(Out);
  S->print(OS);
  return Out;
}

// ------------------------------------------------------------------ classification helpers

bool isSyncCalleeName(StringRef N) {
  // __syncthreads (barrier0 / barrier.cta.sync.aligned.all), __syncthreads_{count,and,or},
  // __barrier_sync / named barriers, bar.arrive, cluster barriers, __syncwarp.
  return N.starts_with("llvm.nvvm.barrier") || N.starts_with("llvm.nvvm.bar.");
}

bool isSyncAsm(const InlineAsm *IA) {
  StringRef S = IA->getAsmString();
  return S.contains("bar.sync") || S.contains("barrier.sync") || S.contains("bar.arrive") ||
         S.contains("barrier.arrive") || S.contains("bar.red") || S.contains("barrier.red") ||
         S.contains("bar.warp.sync") || S.contains("barrier.cta") || S.contains("barrier.cluster");
}

bool isThreadSreg(StringRef N) {
  return N.starts_with("llvm.nvvm.read.ptx.sreg.tid.") || N == "llvm.nvvm.read.ptx.sreg.laneid" ||
         N.starts_with("llvm.nvvm.read.ptx.sreg.lanemask") || N == "llvm.nvvm.read.ptx.sreg.warpid";
}

bool isSharedGlobal(const Value *V) {
  auto *GV = dyn_cast<GlobalVariable>(V);
  return GV && GV->getAddressSpace() == kSharedAS;
}

// `extern __shared__ T x[]`: all such arrays name the same dynamic shared buffer.
bool isDynShared(const Value *V) {
  auto *GV = dyn_cast<GlobalVariable>(V);
  if (!GV || GV->getAddressSpace() != kSharedAS) return false;
  if (GV->isDeclaration()) return true;
  if (auto *AT = dyn_cast<ArrayType>(GV->getValueType())) return AT->getNumElements() == 0;
  return false;
}

struct Access {
  Instruction *I = nullptr;
  Value *Ptr = nullptr;
  bool Read = false, Write = false, Atomic = false;
  uint64_t Size = 0;  // bytes; 0 = unknown
  SmallVector<const Value *, 2> Objs;
  bool ObjsKnown = true;
  bool Whole = false;  // inline asm: address not modelled, covers the whole object(s)
  BitVector Live;      // interval starts this access can be reached from
};

struct Loc {
  std::string File;
  unsigned Line = 0, Col = 0;
};

Loc locOf(const Instruction *I) {
  Loc L;
  if (const DILocation *DL = I->getDebugLoc().get()) {
    L.File = DL->getFilename().str();
    L.Line = DL->getLine();
    L.Col = DL->getColumn();
  }
  return L;
}

json::Object locJson(const Instruction *I, const Access &A) {
  Loc L = locOf(I);
  json::Object O;
  O["file"] = L.File;
  O["line"] = (int64_t)L.Line;
  O["col"] = (int64_t)L.Col;
  O["op"] = A.Whole ? "asm" : A.Atomic ? "atomic" : (isa<LoadInst>(I) ? "load" : isa<StoreInst>(I) ? "store" : "call");
  O["bytes"] = (int64_t)A.Size;
  return O;
}

// Push zero/sign extensions through adds and constant multiplies, so `zext(t + k)` and
// `zext(t)` share terms. Assumes index arithmetic on a shared-memory address does not wrap:
// the final index of an inbounds GEP into a block's shared memory (at most a few hundred KiB)
// is small, and so are the thread indices and offsets it is built from.
struct ExtDistributor : public SCEVRewriteVisitor<ExtDistributor> {
  explicit ExtDistributor(ScalarEvolution &SE) : SCEVRewriteVisitor(SE) {}
  static const SCEV *rewrite(const SCEV *S, ScalarEvolution &SE) {
    ExtDistributor R(SE);
    return R.visit(S);
  }
  const SCEV *leaf(const SCEV *Op, Type *Ty) {
    return SE.isKnownNonNegative(Op) ? SE.getZeroExtendExpr(Op, Ty) : SE.getSignExtendExpr(Op, Ty);
  }
  const SCEV *spread(const SCEV *Op, Type *Ty) {
    if (auto *A = dyn_cast<SCEVAddExpr>(Op)) {
      const SCEV *Sum = SE.getZero(Ty);
      for (const SCEV *X : A->operands()) Sum = SE.getAddExpr(Sum, spread(X, Ty));
      return Sum;
    }
    if (auto *M = dyn_cast<SCEVMulExpr>(Op))
      if (M->getNumOperands() == 2)
        if (auto *C = dyn_cast<SCEVConstant>(M->getOperand(0)))
          return visit(SE.getMulExpr(SE.getSignExtendExpr(C, Ty), spread(M->getOperand(1), Ty)));
    if (auto *AR = dyn_cast<SCEVAddRecExpr>(Op))
      if (AR->isAffine())
        return SE.getAddRecExpr(spread(AR->getStart(), Ty), spread(AR->getStepRecurrence(SE), Ty),
                                AR->getLoop(), SCEV::FlagAnyWrap);
    if (auto *E = dyn_cast<SCEVIntegralCastExpr>(Op))
      if (!isa<SCEVTruncateExpr>(E)) return spread(E->getOperand(0), Ty);
    return leaf(Op, Ty);
  }
  // c * (a + b) -> c*a + c*b, so terms shared by two offsets cancel
  const SCEV *visitMulExpr(const SCEVMulExpr *M) {
    if (M->getNumOperands() == 2)
      if (auto *C = dyn_cast<SCEVConstant>(M->getOperand(0))) {
        const SCEV *X = visit(M->getOperand(1));
        if (auto *A = dyn_cast<SCEVAddExpr>(X)) {
          const SCEV *Sum = SE.getZero(M->getType());
          for (const SCEV *Op : A->operands()) Sum = SE.getAddExpr(Sum, visit(SE.getMulExpr(C, Op)));
          return Sum;
        }
        return SE.getMulExpr(C, X);
      }
    return SCEVRewriteVisitor<ExtDistributor>::visitMulExpr(M);
  }
  const SCEV *visitZeroExtendExpr(const SCEVZeroExtendExpr *E) { return spread(visit(E->getOperand(0)), E->getType()); }
  const SCEV *visitSignExtendExpr(const SCEVSignExtendExpr *E) { return spread(visit(E->getOperand(0)), E->getType()); }
};


// Replace each affine loop recurrence {S,+,X}<L> by its smallest (Max=false) or largest
// (Max=true) value over the loop's iterations: S, or S + X * (max backedge-taken count).
struct RecBound : public SCEVRewriteVisitor<RecBound> {
  bool Max;
  bool Failed = false;
  RecBound(ScalarEvolution &SE, bool Max) : SCEVRewriteVisitor(SE), Max(Max) {}
  const SCEV *visitAddRecExpr(const SCEVAddRecExpr *AR) {
    const SCEV *Start = visit(AR->getStart());
    if (!AR->isAffine()) { Failed = true; return AR; }
    const SCEV *Step = visit(AR->getStepRecurrence(SE));
    bool Up = SE.isKnownNonNegative(Step), Down = SE.isKnownNonPositive(Step);
    if (!Up && !Down) { Failed = true; return AR; }
    if (Max != Up) return Start;  // min of an increasing / max of a decreasing recurrence
    const SCEV *BTC = SE.getSymbolicMaxBackedgeTakenCount(AR->getLoop());
    if (isa<SCEVCouldNotCompute>(BTC)) { Failed = true; return AR; }
    BTC = SE.getTruncateOrZeroExtend(BTC, Step->getType());
    return SE.getAddExpr(Start, SE.getMulExpr(Step, BTC));
  }
  static const SCEV *rewrite(const SCEV *S, ScalarEvolution &SE, bool Max) {
    RecBound R(SE, Max);
    const SCEV *X = R.visit(S);
    return R.Failed ? nullptr : X;
  }
};

// Shared-memory effects of an inline asm string, from each statement's opcode:
// ld[.*].shared / ldmatrix read, st[.*].shared / stmatrix / cp.async[.*].shared write,
// atom|red[.*].shared atomic.
void asmSharedEffects(StringRef S, bool &Rd, bool &Wr, bool &At) {
  SmallVector<StringRef, 8> Stmts;
  S.split(Stmts, ';');
  for (StringRef St : Stmts) {
    SmallVector<StringRef, 4> Lines;
    St.split(Lines, '\n');
    for (StringRef Line : Lines) {
      Line = Line.trim();
      if (Line.starts_with("@")) Line = Line.drop_until([](char C) { return C == ' ' || C == '\t'; }).trim();
      StringRef Op = Line.take_until([](char C) { return C == ' ' || C == '\t' || C == '{'; });
      bool Sh = Op.contains(".shared");
      if (Op.starts_with("ldmatrix") || (Op.starts_with("ld.") && Sh)) Rd = true;
      if (Op.starts_with("stmatrix") || (Op.starts_with("st.") && Sh) || (Op.starts_with("cp.async") && Sh))
        Wr = true;
      if ((Op.starts_with("atom.") || Op.starts_with("red.")) && Sh) At = true;
    }
  }
}

static bool otherThreadOverlaps(int64_t G, int64_t D, int64_t SW, int64_t SR);

// ------------------------------------------------------------------ per-function analysis

class KernelAnalysis {
public:
  KernelAnalysis(Function &F, ScalarEvolution &SE, DominatorTree &DT, LoopInfo &LI,
                 const DenseSet<const Function *> &SyncFuncs)
      : F(F), SE(SE), DT(DT), LI(LI), SyncFuncs(SyncFuncs), DL(F.getParent()->getDataLayout()) {}

  void run(raw_ostream &OS, json::Object &Summary);

private:
  Function &F;
  ScalarEvolution &SE;
  DominatorTree &DT;
  LoopInfo &LI;
  const DenseSet<const Function *> &SyncFuncs;
  const DataLayout &DL;

  SmallVector<Access, 32> Accesses;
  DenseMap<const Instruction *, unsigned> BarrierIdx;  // barrier -> interval id (0 = entry)
  DenseSet<const Value *> Tainted;  // values that can differ between threads of a block
  bool UsesTidYZ = false;
  unsigned OpaqueCalls = 0, AsmShared = 0;

  bool isBarrier(const Instruction &I) const;
  bool sharedPointer(Value *P, Access &A) const;
  void collect();
  void intervals();
  void taint();
  bool valueDependsOnTid(const Value *V) const { return Tainted.contains(V); }
  bool scevDependsOnTid(const SCEV *S);
  bool threadStride(const SCEV *Off, uint64_t &G);
  bool mayAlias(const Access &W, const Access &R) const;
  // thread-index guards: Lo <= threadIdx.x < Hi on every path to I (nullptr = unbounded)
  struct TidRange { const SCEV *Lo = nullptr, *Hi = nullptr; };
  TidRange guardRange(const Instruction *I);
  void addGuard(Value *Cond, bool Truth, TidRange &R, unsigned Depth);
  std::optional<int64_t> tidXCoefficient(const SCEV *O);
  bool provablyDisjoint(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR);
  SmallVector<const Value *, 4> TidXCalls;
  const Value *NtidX = nullptr;
  // barrier-free reachability (block level) for the concurrency test
  DenseMap<const BasicBlock *, unsigned> BlockNo;
  SmallVector<BasicBlock *, 32> Blocks;
  SmallVector<int, 32> FirstBarrier;          // position of a block's first barrier, -1 if none
  DenseMap<const Instruction *, unsigned> Pos;  // position within its block
  SmallVector<BitVector, 32> FromStart;       // blocks whose prefix is reachable from a block's start
  SmallVector<BitVector, 32> Into;            // transpose of FromStart
  SmallVector<const Instruction *, 8> Starts; // interval start id -> barrier (nullptr = entry)
  void reachability();
  bool inPrefix(const Instruction *I) const;
  int barrierAfter(const Instruction *I) const;
  bool reaches(const Instruction *A, const Instruction *B) const;
  bool startReachesEnd(unsigned S, const BasicBlock *D) const;
  bool concurrent(const Access &A, const Access &B) const;
  bool xorPartners(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR);
  bool pinned(const Access &A, const SCEV *&At);
  bool linearize(const SCEV *O, int64_t &C, SmallVectorImpl<const SCEV *> &Others);
  bool isNtidMultiple(const SCEV *S, int64_t C);
  bool blockStrided(const SCEV *OW, const SCEV *OR, int64_t SW, int64_t SR);
  bool pinnedDisjoint(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR);
  const SCEV *atTid(const SCEV *O, const SCEV *T);
  const Value *sharedObjectOf(const Value *V, unsigned Depth);
  // loops holding both accesses of the pair being classified that can go round with no
  // barrier: the two accesses may come from different iterations, so a value that changes
  // between iterations (an induction variable, a phi) is not the same on both sides
  SmallVector<const Loop *, 2> CurLoops;
  bool barrierFreeCycle(const Loop *L) const;
  bool variant(const SCEV *S) const {
    for (const Loop *L : CurLoops)
      if (S && !SE.isLoopInvariant(S, L)) return true;
    return false;
  }
  // returns empty string if the pair cannot exchange data between threads
  std::string classify(const Access &W, const Access &R);
  std::string Dbg;
};

bool KernelAnalysis::isBarrier(const Instruction &I) const {
  auto *CB = dyn_cast<CallBase>(&I);
  if (!CB) return false;
  if (auto *IA = dyn_cast<InlineAsm>(CB->getCalledOperand())) return isSyncAsm(IA);
  if (const Function *Callee = CB->getCalledFunction()) {
    if (isSyncCalleeName(Callee->getName())) return true;
    return SyncFuncs.contains(Callee);
  }
  return false;
}

bool KernelAnalysis::sharedPointer(Value *P, Access &A) const {
  if (!P || !P->getType()->isPointerTy()) return false;
  SmallVector<const Value *, 4> Objs;
  getUnderlyingObjects(P, Objs, nullptr, 0);
  bool AnyShared = P->getType()->getPointerAddressSpace() == kSharedAS;
  bool AllKnown = true;
  for (const Value *O : Objs) {
    if (isSharedGlobal(O)) AnyShared = true;
    else AllKnown = false;
  }
  if (!AnyShared) return false;
  A.Ptr = P;
  for (const Value *O : Objs)
    if (isSharedGlobal(O)) A.Objs.push_back(O);
  A.ObjsKnown = AllKnown;
  return true;
}

void KernelAnalysis::collect() {
  unsigned NextBarrier = 1;
  for (BasicBlock &BB : F) {
    for (Instruction &I : BB) {
      if (auto *CB = dyn_cast<CallBase>(&I)) {
        if (const Function *Callee = CB->getCalledFunction()) {
          StringRef N = Callee->getName();
          if (isThreadSreg(N) && (N.ends_with(".y") || N.ends_with(".z"))) UsesTidYZ = true;
        }
      }
      if (isBarrier(I)) {
        BarrierIdx[&I] = NextBarrier++;
        continue;
      }
      Access A;
      A.I = &I;
      if (auto *LI = dyn_cast<LoadInst>(&I)) {
        if (!sharedPointer(LI->getPointerOperand(), A)) continue;
        A.Read = true;
        A.Atomic = LI->isAtomic();
        A.Size = DL.getTypeStoreSize(LI->getType()).getFixedValue();
      } else if (auto *SI = dyn_cast<StoreInst>(&I)) {
        if (!sharedPointer(SI->getPointerOperand(), A)) continue;
        A.Write = true;
        A.Atomic = SI->isAtomic();
        A.Size = DL.getTypeStoreSize(SI->getValueOperand()->getType()).getFixedValue();
      } else if (auto *RMW = dyn_cast<AtomicRMWInst>(&I)) {
        if (!sharedPointer(RMW->getPointerOperand(), A)) continue;
        A.Read = A.Write = A.Atomic = true;
        A.Size = DL.getTypeStoreSize(RMW->getValOperand()->getType()).getFixedValue();
      } else if (auto *CX = dyn_cast<AtomicCmpXchgInst>(&I)) {
        if (!sharedPointer(CX->getPointerOperand(), A)) continue;
        A.Read = A.Write = A.Atomic = true;
        A.Size = DL.getTypeStoreSize(CX->getCompareOperand()->getType()).getFixedValue();
      } else if (auto *MI = dyn_cast<MemIntrinsic>(&I)) {
        uint64_t Len = 0;
        if (auto *C = dyn_cast<ConstantInt>(MI->getLength())) Len = C->getZExtValue();
        Access D = A;
        if (sharedPointer(MI->getRawDest(), D)) {
          D.Write = true;
          D.Size = Len;
          Accesses.push_back(D);
        }
        if (auto *MT = dyn_cast<MemTransferInst>(MI)) {
          Access S = A;
          if (sharedPointer(MT->getRawSource(), S)) {
            S.Read = true;
            S.Size = Len;
            Accesses.push_back(S);
          }
        }
        continue;
      } else if (auto *CB = dyn_cast<CallBase>(&I);
                 CB && isa<InlineAsm>(CB->getCalledOperand())) {
        // ld.shared / ldmatrix / st.shared / stmatrix / cp.async / atom|red.shared in inline asm:
        // the address is an integer operand (often from cvta.to.shared); model the access as
        // covering every shared array the operands are derived from
        bool Rd = false, Wr = false, At = false;
        asmSharedEffects(cast<InlineAsm>(CB->getCalledOperand())->getAsmString(), Rd, Wr, At);
        if (!Rd && !Wr && !At) continue;
        SmallPtrSet<const Value *, 4> Objs;
        for (Value *Arg : CB->args())
          if (const Value *O = sharedObjectOf(Arg, 0)) Objs.insert(O);
        if (Objs.empty()) { ++AsmShared; continue; }
        A.Whole = true;
        A.Read = Rd || At;
        A.Write = Wr || At;
        A.Atomic = At && !Rd && !Wr;
        for (const Value *O : Objs) A.Objs.push_back(O);
      } else if (auto *CB = dyn_cast<CallBase>(&I)) {
        bool SharedArg = false;
        for (Value *Arg : CB->args()) {
          Access Tmp;
          if (sharedPointer(Arg, Tmp)) SharedArg = true;
        }
        if (!SharedArg) continue;
        if (isa<InlineAsm>(CB->getCalledOperand())) {
          ++AsmShared;
          continue;
        }
        const Function *Callee = CB->getCalledFunction();
        if (Callee && Callee->isIntrinsic()) {
          StringRef N = Callee->getName();
          // cp.async: asynchronous write of the shared destination (first pointer operand)
          if (N.contains("cp.async") && !N.contains("wait") && !N.contains("commit")) {
            for (Value *Arg : CB->args()) {
              Access W = A;
              if (sharedPointer(Arg, W)) {
                W.Write = true;
                Accesses.push_back(W);
                break;
              }
            }
          }
          // mbarrier objects, ldmatrix/stmatrix and the rest: not modelled
          continue;
        }
        ++OpaqueCalls;  // device function left out of line that takes a shared pointer
        continue;
      } else {
        continue;
      }
      Accesses.push_back(A);
    }
  }
}

void KernelAnalysis::intervals() {
  unsigned N = BarrierIdx.size() + 1;
  DenseMap<const BasicBlock *, BitVector> Out;
  for (BasicBlock &BB : F) Out[&BB] = BitVector(N);
  auto transfer = [&](BasicBlock &BB, BitVector Cur) {
    for (Instruction &I : BB) {
      auto It = BarrierIdx.find(&I);
      if (It != BarrierIdx.end()) {
        Cur.reset();
        Cur.set(It->second);
      }
    }
    return Cur;
  };
  auto inOf = [&](BasicBlock &BB) {
    BitVector In(N);
    if (&BB == &F.getEntryBlock()) In.set(0);
    for (BasicBlock *P : predecessors(&BB)) In |= Out[P];
    return In;
  };
  bool Changed = true;
  while (Changed) {
    Changed = false;
    for (BasicBlock &BB : F) {
      BitVector NewOut = transfer(BB, inOf(BB));
      if (NewOut != Out[&BB]) {
        Out[&BB] = NewOut;
        Changed = true;
      }
    }
  }
  DenseMap<const Instruction *, SmallVector<unsigned, 2>> AccIdx;
  for (unsigned i = 0; i < Accesses.size(); ++i) AccIdx[Accesses[i].I].push_back(i);
  for (BasicBlock &BB : F) {
    BitVector Cur = inOf(BB);
    for (Instruction &I : BB) {
      auto It = BarrierIdx.find(&I);
      if (It != BarrierIdx.end()) {
        Cur.reset();
        Cur.set(It->second);
        continue;
      }
      auto A = AccIdx.find(&I);
      if (A != AccIdx.end())
        for (unsigned i : A->second) Accesses[i].Live = Cur;
    }
  }
}

// Forward taint from the thread-index special registers through every user (arithmetic,
// phis, selects, loads from tainted addresses, call results with tainted arguments).
void KernelAnalysis::taint() {
  SmallVector<const Value *, 32> Work;
  for (Instruction &I : instructions(F)) {
    auto *CB = dyn_cast<CallBase>(&I);
    if (!CB) continue;
    bool Src = false;
    if (const Function *Callee = CB->getCalledFunction()) {
      Src = isThreadSreg(Callee->getName());
      if (Callee->getName() == "llvm.nvvm.read.ptx.sreg.tid.x") TidXCalls.push_back(CB);
      if (Callee->getName() == "llvm.nvvm.read.ptx.sreg.ntid.x" && !NtidX) NtidX = CB;
    }
    if (auto *IA = dyn_cast<InlineAsm>(CB->getCalledOperand())) {
      StringRef S = IA->getAsmString();
      Src = S.contains("%tid") || S.contains("%laneid") || S.contains("%lanemask");
    }
    if (Src && Tainted.insert(CB).second) Work.push_back(CB);
  }
  while (!Work.empty()) {
    const Value *V = Work.pop_back_val();
    for (const User *U : V->users()) {
      auto *I = dyn_cast<Instruction>(U);
      if (!I || I->getType()->isVoidTy()) continue;
      if (Tainted.insert(I).second) Work.push_back(I);
    }
  }
}

bool KernelAnalysis::scevDependsOnTid(const SCEV *S) {
  return SCEVExprContains(S, [&](const SCEV *X) {
    if (auto *U = dyn_cast<SCEVUnknown>(X)) return valueDependsOnTid(U->getValue());
    return false;
  });
}

// gcd of the constant coefficients of the thread-indexed terms of a byte offset
bool KernelAnalysis::threadStride(const SCEV *Off, uint64_t &G) {
  G = 0;
  bool Ok = true;
  std::function<void(const SCEV *)> Visit = [&](const SCEV *T) {
    if (!Ok || !scevDependsOnTid(T)) return;
    if (auto *A = dyn_cast<SCEVAddExpr>(T)) {
      for (const SCEV *Op : A->operands()) Visit(Op);
      return;
    }
    if (auto *AR = dyn_cast<SCEVAddRecExpr>(T)) {
      if (scevDependsOnTid(AR->getStepRecurrence(SE))) { Ok = false; return; }
      Visit(AR->getStart());
      return;
    }
    if (auto *M = dyn_cast<SCEVMulExpr>(T)) {
      auto *C = dyn_cast<SCEVConstant>(M->getOperand(0));
      if (C && M->getNumOperands() == 2) {
        uint64_t Coef = C->getAPInt().abs().getLimitedValue();
        G = std::gcd(G, Coef);
        return;
      }
      Ok = false;  // symbolic coefficient (e.g. tid * blockDim)
      return;
    }
    G = std::gcd(G, (uint64_t)1);  // casts, udiv, unknowns: unit stride
  };
  Visit(Off);
  return Ok;
}


static bool isTidX(const Value *V) {
  while (auto *C = dyn_cast<CastInst>(V)) V = C->getOperand(0);
  auto *CB = dyn_cast<CallBase>(V);
  return CB && CB->getCalledFunction() &&
         CB->getCalledFunction()->getName() == "llvm.nvvm.read.ptx.sreg.tid.x";
}

void KernelAnalysis::addGuard(Value *Cond, bool Truth, TidRange &R, unsigned Depth) {
  if (Depth > 4) return;
  Value *A, *B;
  using namespace PatternMatch;
  if (Truth && match(Cond, m_LogicalAnd(m_Value(A), m_Value(B)))) {
    addGuard(A, true, R, Depth + 1);
    addGuard(B, true, R, Depth + 1);
    return;
  }
  if (!Truth && match(Cond, m_LogicalOr(m_Value(A), m_Value(B)))) {
    addGuard(A, false, R, Depth + 1);
    addGuard(B, false, R, Depth + 1);
    return;
  }
  auto *Cmp = dyn_cast<ICmpInst>(Cond);
  if (!Cmp) return;
  ICmpInst::Predicate P = Truth ? Cmp->getPredicate() : Cmp->getInversePredicate();
  Value *X = Cmp->getOperand(0), *Y = Cmp->getOperand(1);
  if (!isTidX(X) && isTidX(Y)) {
    std::swap(X, Y);
    P = ICmpInst::getSwappedPredicate(P);
  }
  if (!isTidX(X) || valueDependsOnTid(Y) || !SE.isSCEVable(Y->getType()) || TidXCalls.empty()) return;
  Type *TT = TidXCalls.front()->getType();
  const SCEV *B0 = SE.getTruncateOrZeroExtend(SE.getSCEV(Y), TT);
  const SCEV *One = SE.getOne(TT);
  switch (P) {
  case ICmpInst::ICMP_ULT: case ICmpInst::ICMP_SLT: if (!R.Hi) R.Hi = B0; break;
  case ICmpInst::ICMP_ULE: case ICmpInst::ICMP_SLE: if (!R.Hi) R.Hi = SE.getAddExpr(B0, One); break;
  case ICmpInst::ICMP_UGT: case ICmpInst::ICMP_SGT: if (!R.Lo) R.Lo = SE.getAddExpr(B0, One); break;
  case ICmpInst::ICMP_UGE: case ICmpInst::ICMP_SGE: if (!R.Lo) R.Lo = B0; break;
  case ICmpInst::ICMP_EQ:
    if (!R.Lo) R.Lo = B0;
    if (!R.Hi) R.Hi = SE.getAddExpr(B0, One);
    break;
  default: break;
  }
}

KernelAnalysis::TidRange KernelAnalysis::guardRange(const Instruction *I) {
  TidRange R;
  const BasicBlock *BB = I->getParent();
  for (DomTreeNode *N = DT.getNode(BB); N && N->getIDom(); N = N->getIDom()) {
    BasicBlock *D = N->getIDom()->getBlock();
    auto *Br = dyn_cast<BranchInst>(D->getTerminator());
    if (!Br || !Br->isConditional()) continue;
    for (unsigned S = 0; S < 2; ++S)
      if (DT.dominates(BasicBlockEdge(D, Br->getSuccessor(S)), BB))
        addGuard(Br->getCondition(), S == 0, R, 0);
  }
  if (!R.Hi && NtidX)  // every thread: threadIdx.x < blockDim.x
    R.Hi = SE.getTruncateOrZeroExtend(SE.getSCEV(const_cast<Value *>(NtidX)), TidXCalls.front()->getType());
  return R;
}

// c if O == c*tid.x + (terms free of every thread index), c >= 0
std::optional<int64_t> KernelAnalysis::tidXCoefficient(const SCEV *O) {
  auto isT = [&](const SCEV *S) {
    if (auto *C = dyn_cast<SCEVCastExpr>(S)) S = C->getOperand(0);
    auto *U = dyn_cast<SCEVUnknown>(S);
    return U && isTidX(U->getValue());
  };
  SmallVector<const SCEV *, 8> Terms;
  if (auto *A = dyn_cast<SCEVAddExpr>(O)) for (const SCEV *Op : A->operands()) Terms.push_back(Op);
  else Terms.push_back(O);
  int64_t C = 0;
  for (const SCEV *Tm : Terms) {
    if (!scevDependsOnTid(Tm)) continue;
    if (isT(Tm)) { C += 1; continue; }
    if (auto *M = dyn_cast<SCEVMulExpr>(Tm))
      if (M->getNumOperands() == 2)
        if (auto *K = dyn_cast<SCEVConstant>(M->getOperand(0)))
          if (isT(M->getOperand(1))) { C += K->getAPInt().getSExtValue(); continue; }
    return std::nullopt;
  }
  if (C < 0) return std::nullopt;  // 0: the offset does not depend on the thread
  return C;
}

// The byte ranges the two accesses can touch, over the threads their tid.x guards admit,
// do not intersect (offsets increase with tid.x; tid.x >= 0).
bool KernelAnalysis::provablyDisjoint(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR) {
  if (TidXCalls.empty() || W.Size == 0 || R.Size == 0) return false;
  {
    int64_t C1 = 0, C2 = 0;
    SmallVector<const SCEV *, 8> X1, X2;
    if (!linearize(OW, C1, X1) || !linearize(OR, C2, X2) || C1 < 0 || C2 < 0) return false;
  }
  Type *TT = TidXCalls.front()->getType();
  auto bounded = [&](const SCEV *X, bool Max) -> const SCEV * {
    if (!X) return nullptr;
    const SCEV *B = RecBound::rewrite(X, SE, Max);
    return B ? ExtDistributor::rewrite(B, SE) : nullptr;
  };
  auto ends = [&](const Access &A, const SCEV *O, const SCEV *&Min, const SCEV *&MaxEnd) {
    TidRange G = guardRange(A.I);
    if (variant(G.Lo)) G.Lo = nullptr;
    if (variant(G.Hi)) G.Hi = nullptr;
    Min = bounded(atTid(O, G.Lo ? G.Lo : SE.getZero(TT)), false);
    if (variant(Min)) Min = nullptr;
    MaxEnd = nullptr;
    if (G.Hi)
      if (const SCEV *Mx = bounded(atTid(O, SE.getMinusSCEV(G.Hi, SE.getOne(TT))), true))
        if (!variant(Mx)) MaxEnd = SE.getAddExpr(Mx, SE.getConstant(Mx->getType(), A.Size));
  };
  const SCEV *MinW, *EndW, *MinR, *EndR;
  ends(W, OW, MinW, EndW);
  ends(R, OR, MinR, EndR);
  auto le = [&](const SCEV *A, const SCEV *B) {  // A <= B provable
    if (!A || !B || A->getType() != B->getType()) return false;
    return SE.isKnownNonNegative(SE.getMinusSCEV(B, A));
  };
  return le(EndW, MinR) || le(EndR, MinW);
}

void KernelAnalysis::reachability() {
  for (BasicBlock &BB : F) {
    BlockNo[&BB] = Blocks.size();
    Blocks.push_back(&BB);
    int First = -1, P = 0;
    for (Instruction &I : BB) {
      Pos[&I] = P;
      if (First < 0 && BarrierIdx.count(&I)) First = P;
      ++P;
    }
    FirstBarrier.push_back(First);
  }
  unsigned N = Blocks.size();
  FromStart.assign(N, BitVector(N));
  for (unsigned i = 0; i < N; ++i) FromStart[i].set(i);
  bool Changed = true;
  while (Changed) {
    Changed = false;
    for (unsigned i = 0; i < N; ++i) {
      if (FirstBarrier[i] >= 0) continue;  // the block's barrier stops the path
      BitVector Old = FromStart[i];
      for (BasicBlock *Sc : successors(Blocks[i])) FromStart[i] |= FromStart[BlockNo[Sc]];
      if (FromStart[i] != Old) Changed = true;
    }
  }
  Into.assign(N, BitVector(N));
  for (unsigned i = 0; i < N; ++i)
    for (unsigned b : FromStart[i].set_bits()) Into[b].set(i);
  Starts.assign(BarrierIdx.size() + 1, nullptr);
  for (auto &KV : BarrierIdx) Starts[KV.second] = KV.first;
}

bool KernelAnalysis::inPrefix(const Instruction *I) const {
  int F0 = FirstBarrier[BlockNo.lookup(I->getParent())];
  return F0 < 0 || (int)Pos.lookup(I) < F0;
}

// position of the first barrier after I in its block, -1 if none
int KernelAnalysis::barrierAfter(const Instruction *I) const {
  for (const Instruction *J = I->getNextNode(); J; J = J->getNextNode())
    if (BarrierIdx.count(J)) return Pos.lookup(J);
  return -1;
}

// a thread can execute A and later B with no barrier in between
bool KernelAnalysis::reaches(const Instruction *A, const Instruction *B) const {
  const BasicBlock *X = A->getParent(), *Y = B->getParent();
  int Next = barrierAfter(A);
  if (X == Y && Pos.lookup(B) > Pos.lookup(A) && (Next < 0 || (int)Pos.lookup(B) < Next)) return true;
  if (Next >= 0 || !inPrefix(B)) return false;
  for (const BasicBlock *Sc : successors(X))
    if (FromStart[BlockNo.lookup(Sc)].test(BlockNo.lookup(Y))) return true;
  return false;
}

// interval start S reaches the end (branch) of block D with no barrier in between
bool KernelAnalysis::startReachesEnd(unsigned S, const BasicBlock *D) const {
  unsigned d = BlockNo.lookup(D);
  if (S == 0) return FirstBarrier[d] < 0 && FromStart[BlockNo.lookup(&F.getEntryBlock())].test(d);
  const Instruction *B = Starts[S];
  if (barrierAfter(B) >= 0) return false;
  if (B->getParent() == D) return true;
  if (FirstBarrier[d] >= 0) return false;
  for (const BasicBlock *Sc : successors(B->getParent()))
    if (FromStart[BlockNo.lookup(Sc)].test(d)) return true;
  return false;
}

// Can A and B run at the same time in two threads of a block? They must share an interval
// start, and either one follows the other with no barrier in between, or the threads part
// ways at a branch whose condition differs between threads (all threads take a uniform
// branch the same way, so accesses on its two sides never meet).
bool KernelAnalysis::concurrent(const Access &A, const Access &B) const {
  if (!A.Live.anyCommon(B.Live)) return false;
  if (reaches(A.I, B.I) || reaches(B.I, A.I)) return true;
  if (!inPrefix(A.I) || !inPrefix(B.I)) return false;
  const BitVector &IA = Into[BlockNo.lookup(A.I->getParent())];
  const BitVector &IB = Into[BlockNo.lookup(B.I->getParent())];
  BitVector Common = A.Live;
  Common &= B.Live;
  for (const BasicBlock *D : Blocks) {
    const Instruction *T = D->getTerminator();
    Value *Cond = nullptr;
    if (auto *Br = dyn_cast<BranchInst>(T)) {
      if (Br->isConditional()) Cond = Br->getCondition();
    } else if (auto *Sw = dyn_cast<SwitchInst>(T)) {
      Cond = Sw->getCondition();
    }
    if (!Cond || !Tainted.contains(Cond)) continue;
    bool Reached = false;
    for (unsigned S : Common.set_bits())
      if (startReachesEnd(S, D)) { Reached = true; break; }
    if (!Reached) continue;
    for (const BasicBlock *S1 : successors(D))
      for (const BasicBlock *S2 : successors(D))
        if (S1 != S2 && IA.test(BlockNo.lookup(S1)) && IB.test(BlockNo.lookup(S2))) return true;
  }
  return false;
}

// Bitonic-style partners: thread t touches s[t] and s[t ^ j] only when (t ^ j) > t, j the
// same for all threads. The pairs {t, t ^ j} with t < t ^ j never share an element.
bool KernelAnalysis::xorPartners(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR) {
  // O = c * X + rest, X the one thread-varying leaf, rest thread-uniform
  auto split = [&](const SCEV *O, int64_t &C, const Value *&X, const SCEV *&Rest) {
    SmallVector<const SCEV *, 8> Terms;
    if (auto *A = dyn_cast<SCEVAddExpr>(O)) for (const SCEV *Op : A->operands()) Terms.push_back(Op);
    else Terms.push_back(O);
    X = nullptr;
    Rest = SE.getZero(O->getType());
    for (const SCEV *Tm : Terms) {
      if (!scevDependsOnTid(Tm)) { Rest = SE.getAddExpr(Rest, Tm); continue; }
      if (X) return false;
      int64_t K = 1;
      const SCEV *L = Tm;
      if (auto *M = dyn_cast<SCEVMulExpr>(Tm)) {
        auto *Kc = dyn_cast<SCEVConstant>(M->getOperand(0));
        if (!Kc || M->getNumOperands() != 2) return false;
        K = Kc->getAPInt().getSExtValue();
        L = M->getOperand(1);
      }
      if (auto *Cst = dyn_cast<SCEVCastExpr>(L)) L = Cst->getOperand(0);
      auto *U = dyn_cast<SCEVUnknown>(L);
      if (!U) return false;
      C = K;
      X = U->getValue();
      while (auto *CI = dyn_cast<CastInst>(X)) X = CI->getOperand(0);
    }
    return X != nullptr;
  };
  int64_t CW = 0, CR = 0;
  const Value *XW, *XR;
  const SCEV *RW, *RR;
  if (!split(OW, CW, XW, RW) || !split(OR, CR, XR, RR) || CW != CR || RW != RR) return false;
  // find x = t ^ j with {XW, XR} within {t, x}
  const BinaryOperator *Xor = nullptr;
  for (const Value *V : {XW, XR})
    if (auto *BO = dyn_cast<BinaryOperator>(V))
      if (BO->getOpcode() == Instruction::Xor) Xor = BO;
  if (!Xor) return false;
  const Value *T = Xor->getOperand(0), *J = Xor->getOperand(1);
  if (Tainted.contains(J)) std::swap(T, J);
  if (Tainted.contains(J) || !Tainted.contains(T)) return false;
  auto member = [&](const Value *V) { return V == T || V == Xor; };
  if (!member(XW) || !member(XR)) return false;
  // both accesses only under (t ^ j) > t
  auto guarded = [&](const Instruction *I) {
    const BasicBlock *BB = I->getParent();
    for (DomTreeNode *N = DT.getNode(BB); N && N->getIDom(); N = N->getIDom()) {
      BasicBlock *D = N->getIDom()->getBlock();
      auto *Br = dyn_cast<BranchInst>(D->getTerminator());
      if (!Br || !Br->isConditional()) continue;
      auto *Cmp = dyn_cast<ICmpInst>(Br->getCondition());
      if (!Cmp) continue;
      for (unsigned S = 0; S < 2; ++S) {
        if (!DT.dominates(BasicBlockEdge(D, Br->getSuccessor(S)), BB)) continue;
        ICmpInst::Predicate P = S == 0 ? Cmp->getPredicate() : Cmp->getInversePredicate();
        const Value *A = Cmp->getOperand(0), *B = Cmp->getOperand(1);
        auto strip = [](const Value *V) { while (auto *CI = dyn_cast<CastInst>(V)) V = CI->getOperand(0); return V; };
        A = strip(A);
        B = strip(B);
        if (A == T && B == Xor) { std::swap(A, B); P = ICmpInst::getSwappedPredicate(P); }
        if (A == Xor && B == T && (P == ICmpInst::ICMP_UGT || P == ICmpInst::ICMP_SGT)) return true;
      }
    }
    return false;
  };
  return guarded(W.I) && guarded(R.I);
}

// The shared array an integer or pointer value is derived from: through casts, integer
// arithmetic, cvta (inline asm or intrinsic) and GEPs.
const Value *KernelAnalysis::sharedObjectOf(const Value *V, unsigned Depth) {
  if (Depth > 12 || !V) return nullptr;
  if (V->getType()->isPointerTy()) {
    const Value *O = getUnderlyingObject(V, 0);
    if (isSharedGlobal(O)) return O;
  }
  if (auto *C = dyn_cast<CastInst>(V)) return sharedObjectOf(C->getOperand(0), Depth + 1);
  if (auto *CE = dyn_cast<ConstantExpr>(V))
    if (CE->isCast()) return sharedObjectOf(CE->getOperand(0), Depth + 1);
  if (auto *BO = dyn_cast<BinaryOperator>(V)) {
    if (const Value *O = sharedObjectOf(BO->getOperand(0), Depth + 1)) return O;
    return sharedObjectOf(BO->getOperand(1), Depth + 1);
  }
  if (auto *CB = dyn_cast<CallBase>(V)) {
    bool Cvta = isa<InlineAsm>(CB->getCalledOperand()) &&
                cast<InlineAsm>(CB->getCalledOperand())->getAsmString().contains("cvta");
    if (const Function *F0 = CB->getCalledFunction())
      Cvta |= F0->getName().contains("ptr.gen.to") || F0->getName().contains("cvta");
    if (Cvta)
      for (const Value *Arg : CB->args())
        if (const Value *O = sharedObjectOf(Arg, Depth + 1)) return O;
  }
  if (auto *GEP = dyn_cast<GEPOperator>(V)) return sharedObjectOf(GEP->getPointerOperand(), Depth + 1);
  return nullptr;
}

// threadIdx.x := T in O, normalised; nullptr if O still depends on a thread index
const SCEV *KernelAnalysis::atTid(const SCEV *O, const SCEV *T) {
  ValueToSCEVMapTy Map;
  for (const Value *V : TidXCalls) Map[V] = SE.getTruncateOrZeroExtend(T, V->getType());
  const SCEV *X = ExtDistributor::rewrite(SCEVParameterRewriter::rewrite(O, SE, Map), SE);
  return scevDependsOnTid(X) ? nullptr : X;
}

// A's guards admit a single threadIdx.x (in a block that only uses .x): its value
bool KernelAnalysis::pinned(const Access &A, const SCEV *&At) {
  if (UsesTidYZ || TidXCalls.empty()) return false;
  TidRange G = guardRange(A.I);
  if (!G.Lo || !G.Hi) return false;
  if (!SE.getMinusSCEV(G.Hi, G.Lo)->isOne()) return false;
  At = G.Lo;
  return true;
}

// One side runs in a single thread c (or both do, the same c); the other side's offset is
// g*tid.x + rest: the only other threads whose bytes could meet it are g apart.
bool KernelAnalysis::pinnedDisjoint(const Access &W, const SCEV *OW, const Access &R, const SCEV *OR) {
  const SCEV *CW = nullptr, *CR = nullptr;
  bool PW = pinned(W, CW), PR = pinned(R, CR);
  if (PW && PR) return CW == CR;
  if (!PW && !PR) return false;
  const SCEV *C = PW ? CW : CR;
  std::optional<int64_t> G = tidXCoefficient(PW ? OR : OW);
  if (!G || *G <= 0) return false;
  const SCEV *AW = atTid(OW, C), *AR = atTid(OR, C);
  if (!AW || !AR || AW->getType() != AR->getType() || variant(AW) || variant(AR)) return false;
  auto *D = dyn_cast<SCEVConstant>(SE.getMinusSCEV(AR, AW));
  if (!D) return false;
  return !otherThreadOverlaps(*G, D->getAPInt().getSExtValue(), W.Size, R.Size);
}

// O == C * tid.x + sum(Others), each of Others thread-uniform (loop recurrences split into
// their start and their step)
bool KernelAnalysis::linearize(const SCEV *O, int64_t &C, SmallVectorImpl<const SCEV *> &Others) {
  if (!scevDependsOnTid(O)) { Others.push_back(O); return true; }
  if (auto *A = dyn_cast<SCEVAddExpr>(O)) {
    for (const SCEV *Op : A->operands())
      if (!linearize(Op, C, Others)) return false;
    return true;
  }
  if (auto *AR = dyn_cast<SCEVAddRecExpr>(O)) {
    if (!AR->isAffine()) return false;
    const SCEV *Step = AR->getStepRecurrence(SE);
    if (scevDependsOnTid(Step)) return false;
    Others.push_back(Step);
    return linearize(AR->getStart(), C, Others);
  }
  auto isT = [&](const SCEV *S) {
    if (auto *Cs = dyn_cast<SCEVCastExpr>(S)) S = Cs->getOperand(0);
    auto *U = dyn_cast<SCEVUnknown>(S);
    return U && isTidX(U->getValue());
  };
  if (isT(O)) { C += 1; return true; }
  if (auto *M = dyn_cast<SCEVMulExpr>(O))
    if (M->getNumOperands() == 2)
      if (auto *K = dyn_cast<SCEVConstant>(M->getOperand(0)))
        if (isT(M->getOperand(1))) { C += K->getAPInt().getSExtValue(); return true; }
  return false;
}

// S is an integer multiple of C * blockDim.x
bool KernelAnalysis::isNtidMultiple(const SCEV *S, int64_t C) {
  if (S->isZero()) return true;
  if (auto *A = dyn_cast<SCEVAddExpr>(S)) {
    for (const SCEV *Op : A->operands())
      if (!isNtidMultiple(Op, C)) return false;
    return true;
  }
  if (auto *AR = dyn_cast<SCEVAddRecExpr>(S))
    return AR->isAffine() && isNtidMultiple(AR->getStart(), C) && isNtidMultiple(AR->getStepRecurrence(SE), C);
  // product of factors (through casts): constants multiply to a multiple of C, one is blockDim.x
  int64_t K = 1;
  bool Ntid = false;
  std::function<void(const SCEV *)> Factors = [&](const SCEV *X) {
    if (auto *Cs = dyn_cast<SCEVIntegralCastExpr>(X)) return Factors(Cs->getOperand(0));
    if (auto *M = dyn_cast<SCEVMulExpr>(X)) {
      for (const SCEV *Op : M->operands()) Factors(Op);
      return;
    }
    if (auto *Kc = dyn_cast<SCEVConstant>(X)) { K *= Kc->getAPInt().getSExtValue(); return; }
    if (auto *U = dyn_cast<SCEVUnknown>(X))
      if (auto *CB = dyn_cast<CallBase>(U->getValue()))
        if (CB->getCalledFunction() && CB->getCalledFunction()->getName() == "llvm.nvvm.read.ptx.sreg.ntid.x")
          Ntid = true;
  };
  if (!isa<SCEVMulExpr>(S) && !isa<SCEVIntegralCastExpr>(S)) return false;
  Factors(S);
  return Ntid && C != 0 && K % C == 0;
}

// Block-stride offsets: both C*tid.x + U + (multiples of C*blockDim.x), same C and U. Two
// threads meet only if their tid.x differ by a multiple of blockDim.x, i.e. never.
bool KernelAnalysis::blockStrided(const SCEV *OW, const SCEV *OR, int64_t SW, int64_t SR) {
  if (!NtidX || SW <= 0 || SR <= 0) return false;
  int64_t CW = 0, CR = 0;
  SmallVector<const SCEV *, 8> XW, XR;
  if (!linearize(OW, CW, XW) || !linearize(OR, CR, XR)) return false;
  if (CW != CR || CW < std::max(SW, SR)) return false;
  const SCEV *UW = SE.getZero(OW->getType()), *UR = SE.getZero(OR->getType());
  for (const SCEV *X : XW)
    if (!isNtidMultiple(X, CW)) UW = SE.getAddExpr(UW, X);
  for (const SCEV *X : XR)
    if (!isNtidMultiple(X, CR)) UR = SE.getAddExpr(UR, X);
  return UW == UR && !variant(UW);
}

bool KernelAnalysis::barrierFreeCycle(const Loop *L) const {
  unsigned H = BlockNo.lookup(L->getHeader());
  if (FirstBarrier[H] >= 0) return false;
  SmallVector<BasicBlock *, 2> Latches;
  L->getLoopLatches(Latches);
  for (BasicBlock *Lt : Latches) {
    unsigned l = BlockNo.lookup(Lt);
    if (FirstBarrier[l] >= 0) continue;
    if (l == H) return true;
    for (const BasicBlock *Sc : successors(L->getHeader()))
      if (FromStart[BlockNo.lookup(Sc)].test(l)) return true;
  }
  return false;
}

bool KernelAnalysis::mayAlias(const Access &W, const Access &R) const {
  if (!W.ObjsKnown || !R.ObjsKnown) return true;
  for (const Value *A : W.Objs)
    for (const Value *B : R.Objs)
      if (A == B || (isDynShared(A) && isDynShared(B))) return true;
  return false;
}

// Is there a k != 0 with  -sR < g*k + d < sW ?  (some other thread's written bytes, at a
// multiple of the thread stride g away, overlap the bytes this read covers)
static bool otherThreadOverlaps(int64_t G, int64_t D, int64_t SW, int64_t SR) {
  if (G <= 0 || SW <= 0 || SR <= 0) return true;
  int64_t Lo = -SR - D, Hi = SW - D;  // need Lo < g*k < Hi
  int64_t FloorLo = Lo >= 0 ? Lo / G : -((-Lo + G - 1) / G);
  for (int64_t K = FloorLo + 1; G * K < Hi; ++K)
    if (K != 0) return true;
  return false;
}

std::string KernelAnalysis::classify(const Access &W, const Access &R) {
  if (W.Whole || R.Whole) return "inline asm access to the same shared array (address not modelled)";
  const SCEV *SW = SE.getSCEV(W.Ptr), *SR = SE.getSCEV(R.Ptr);
  if (SW->getType() != SR->getType()) return "pointers in different address spaces";
  const SCEV *BW = SE.getPointerBase(SW), *BR = SE.getPointerBase(SR);
  auto baseVal = [](const SCEV *B) -> const Value * {
    if (auto *U = dyn_cast<SCEVUnknown>(B)) return U->getValue();
    return nullptr;
  };
  const Value *VW = baseVal(BW), *VR = baseVal(BR);
  bool SameBase = BW == BR || (VW && VR && isDynShared(VW) && isDynShared(VR));
  if (!SameBase) {
    if (VW && VR && isSharedGlobal(VW) && isSharedGlobal(VR)) return "";  // distinct arrays
    return "shared address with an unknown base";
  }
  const SCEV *OW = SE.removePointerBase(SW), *OR = SE.removePointerBase(SR);
  if (OW->getType() != OR->getType()) return "offsets of different widths";
  OW = ExtDistributor::rewrite(OW, SE);
  OR = ExtDistributor::rewrite(OR, SE);
  if (DebugOut) {
    TidRange GW = guardRange(W.I), GR = guardRange(R.I);
    Dbg = "OW=" + str(OW) + " OR=" + str(OR) + " W.tid=[" + str(GW.Lo) + "," + str(GW.Hi) + ") R.tid=[" +
          str(GR.Lo) + "," + str(GR.Hi) + ")";
  }
  const SCEV *D = SE.getMinusSCEV(OR, OW);
  bool Tid = scevDependsOnTid(OW) || scevDependsOnTid(OR);
  int64_t SzW = W.Size, SzR = R.Size;
  CurLoops.clear();
  for (const Loop *L = LI.getLoopFor(W.I->getParent()); L; L = L->getParentLoop())
    if (L->contains(R.I) && barrierFreeCycle(L)) CurLoops.push_back(L);
  if (variant(OW) || variant(OR) || variant(BW) || variant(BR)) {
    // different iterations: only rules that hold for any two iterations
    if (blockStrided(OW, OR, SzW, SzR) || pinnedDisjoint(W, OW, R, OR) || provablyDisjoint(W, OW, R, OR))
      return "";
    return "loop with no barrier: the addresses move between iterations";
  }
  if (D->isZero()) {
    if (Tid || scevDependsOnTid(BW)) return "";  // the same thread-indexed address expression
    if (pinnedDisjoint(W, OW, R, OR)) return "";
    return "same thread-uniform address: one thread's write is read by others";
  }
  if (pinnedDisjoint(W, OW, R, OR) || blockStrided(OW, OR, SzW, SzR)) return "";
  if (auto *C = dyn_cast<SCEVConstant>(D)) {
    int64_t Dv = C->getAPInt().getSExtValue();
    if (!Tid) {
      bool Overlap = SzW <= 0 || SzR <= 0 || (Dv > -SzR && Dv < SzW);
      if (!Overlap) return "";
      return "overlapping thread-uniform addresses";
    }
    uint64_t G;
    if (threadStride(OW, G) && G > 0) {
      if (!otherThreadOverlaps((int64_t)G, Dv, SzW, SzR)) return "";
      if (provablyDisjoint(W, OW, R, OR)) return "";
      return "reads another thread's element (offset " + std::to_string(Dv) + " bytes, thread stride " +
             std::to_string(G) + ")";
    }
    if (provablyDisjoint(W, OW, R, OR)) return "";
    return "thread-indexed addresses " + std::to_string(Dv) + " bytes apart";
  }
  if (!Tid) return "thread-uniform addresses that differ by a variable amount";
  if (provablyDisjoint(W, OW, R, OR) || xorPartners(W, OW, R, OR)) return "";
  return "addresses differ by a thread- or loop-dependent amount";
}

void KernelAnalysis::run(raw_ostream &OS, json::Object &Summary) {
  collect();
  intervals();
  taint();
  reachability();
  std::string Name = demangle(F.getName().str());
  unsigned Reads = 0, Writes = 0, Findings = 0;
  DenseSet<std::pair<const Instruction *, const Instruction *>> Seen;
  std::set<std::string> SeenLoc;
  for (const Access &A : Accesses) {
    Reads += A.Read;
    Writes += A.Write;
  }
  for (const Access &R : Accesses) {
    if (!R.Read) continue;
    for (const Access &W : Accesses) {
      if (!W.Write) continue;
      if (R.Atomic && W.Atomic) continue;
      if (&R == &W && R.Atomic) continue;
      if (!concurrent(R, W)) continue;
      if (!mayAlias(W, R)) continue;
      if (!Seen.insert({R.I, W.I}).second) continue;
      std::string Why = classify(W, R);
      if (Why.empty()) continue;
      Loc LR = locOf(R.I), LW = locOf(W.I);
      std::string Key = LR.File + ":" + std::to_string(LR.Line) + ":" + std::to_string(LR.Col) + "|" + LW.File +
                        ":" + std::to_string(LW.Line) + ":" + std::to_string(LW.Col);
      if (!SeenLoc.insert(Key).second) continue;
      ++Findings;
      json::Object O;
      O["record"] = "finding";
      O["kernel"] = Name;
      O["read"] = locJson(R.I, R);
      O["write"] = locJson(W.I, W);
      O["why"] = Why;
      if (DebugOut) O["debug"] = Dbg;
      OS << json::Value(std::move(O)) << "\n";
    }
  }
  std::string KFile;
  if (DISubprogram *SP = F.getSubprogram()) KFile = SP->getFilename().str();
  json::Object K;
  K["record"] = "kernel";
  K["kernel"] = Name;
  K["file"] = KFile;
  K["shared_reads"] = (int64_t)Reads;
  K["shared_writes"] = (int64_t)Writes;
  K["barriers"] = (int64_t)BarrierIdx.size();
  K["opaque_calls_with_shared_ptr"] = (int64_t)OpaqueCalls;
  K["inline_asm_with_shared_ptr"] = (int64_t)AsmShared;
  K["findings"] = (int64_t)Findings;
  OS << json::Value(std::move(K)) << "\n";
  Summary["findings"] = (int64_t)(Summary.getInteger("findings").value_or(0) + Findings);
  Summary["shared_accesses"] = (int64_t)(Summary.getInteger("shared_accesses").value_or(0) + Accesses.size());
  Summary["barriers"] = (int64_t)(Summary.getInteger("barriers").value_or(0) + BarrierIdx.size());
}

// ------------------------------------------------------------------ module pass

struct BarrierRacePass : PassInfoMixin<BarrierRacePass> {
  PreservedAnalyses run(Module &M, ModuleAnalysisManager &MAM) {
    auto &FAM = MAM.getResult<FunctionAnalysisManagerModuleProxy>(M).getManager();

    DenseSet<const Function *> Kernels;
    for (Function &F : M)
      if (!F.isDeclaration() && F.getCallingConv() == CallingConv::PTX_Kernel) Kernels.insert(&F);
    if (NamedMDNode *NMD = M.getNamedMetadata("nvvm.annotations")) {
      for (MDNode *Op : NMD->operands()) {
        if (Op->getNumOperands() < 2) continue;
        auto *VM = dyn_cast_or_null<ValueAsMetadata>(Op->getOperand(0).get());
        auto *S = dyn_cast_or_null<MDString>(Op->getOperand(1).get());
        if (!VM || !S || S->getString() != "kernel") continue;
        if (auto *F = dyn_cast<Function>(VM->getValue()))
          if (!F->isDeclaration()) Kernels.insert(F);
      }
    }

    // functions that (transitively) execute a barrier: a call to one is a barrier
    DenseSet<const Function *> SyncFuncs;
    bool Changed = true;
    while (Changed) {
      Changed = false;
      for (Function &F : M) {
        if (F.isDeclaration() || SyncFuncs.contains(&F)) continue;
        bool Has = false;
        for (Instruction &I : instructions(F)) {
          auto *CB = dyn_cast<CallBase>(&I);
          if (!CB) continue;
          if (auto *IA = dyn_cast<InlineAsm>(CB->getCalledOperand())) {
            if (isSyncAsm(IA)) { Has = true; break; }
            continue;
          }
          if (const Function *C = CB->getCalledFunction())
            if (isSyncCalleeName(C->getName()) || SyncFuncs.contains(C)) { Has = true; break; }
        }
        if (Has) { SyncFuncs.insert(&F); Changed = true; }
      }
    }

    json::Object Summary;
    Summary["record"] = "module";
    Summary["llvm"] = LLVM_VERSION_STRING;
    Summary["kernels"] = (int64_t)Kernels.size();
    Summary["findings"] = (int64_t)0;
    for (Function &F : M) {
      if (!Kernels.contains(&F)) continue;
      auto &SE = FAM.getResult<ScalarEvolutionAnalysis>(F);
      auto &DT = FAM.getResult<DominatorTreeAnalysis>(F);
      auto &LI = FAM.getResult<LoopAnalysis>(F);
      KernelAnalysis KA(F, SE, DT, LI, SyncFuncs);
      KA.run(outs(), Summary);
    }
    outs() << json::Value(std::move(Summary)) << "\n";
    outs().flush();
    return PreservedAnalyses::all();
  }
};

}  // namespace

extern "C" LLVM_ATTRIBUTE_WEAK PassPluginLibraryInfo llvmGetPassPluginInfo() {
  return {LLVM_PLUGIN_API_VERSION, "BarrierRace", LLVM_VERSION_STRING, [](PassBuilder &PB) {
            PB.registerPipelineParsingCallback(
                [](StringRef Name, ModulePassManager &MPM, ArrayRef<PassBuilder::PipelineElement>) {
                  if (Name != "barrier-race") return false;
                  MPM.addPass(BarrierRacePass());
                  return true;
                });
          }};
}
