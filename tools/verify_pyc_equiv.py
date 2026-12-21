# -*- coding: utf-8 -*-
"""
tools/verify_pyc_equiv.py
驗證候選源碼 .py 與原始 .pyc 位元組碼等價的品質閘門。

比較方式：將候選源碼 compile 成 code object，與 pyc 反序列化出的 code object
遞迴比較每個層級：
  - co_name / co_argcount / co_posonlyargcount / co_kwonlyargcount
  - co_names / co_varnames / co_freevars / co_cellvars
  - co_consts 結構（code object 以外的 const 直接比較，巢狀 code 遞迴比較）
  - dis 指令序列（opname + argrepr，忽略行號與絕對 offset）

輸出 MATCH / MISMATCH，MISMATCH 時印出第一個差異點（含層級路徑）。

用法:
    python tools/verify_pyc_equiv.py <candidate.py> <reference.pyc> [-q]
"""
import argparse
import dis
import importlib.util
import marshal
import sys


def load_pyc_code(pyc_path):
    """從 .pyc 載入頂層 code object（相容 16-byte header 的 cpython-312 格式）"""
    with open(pyc_path, "rb") as f:
        data = f.read()
    if len(data) < 16:
        raise ValueError(f"pyc 太小: {pyc_path}")
    magic = data[:4]
    if magic != importlib.util.MAGIC_NUMBER:
        raise ValueError(
            f"pyc magic 不符: {pyc_path} 有 {magic.hex()}，直譯器需 {importlib.util.MAGIC_NUMBER.hex()}"
        )
    flags = int.from_bytes(data[4:8], "little")
    offset = 16 if (flags & 0x1) == 0 else 16  # 312 兩種皆為 16-byte header
    return marshal.loads(data[offset:])


def compile_source(py_path):
    with open(py_path, "r", encoding="utf-8") as f:
        src = f.read()
    return compile(src, py_path, "exec", dont_inherit=True)


def _instr_seq(code):
    """取得 (opname, argrepr) 序列，忽略行號與 offset。
    LOAD_CONST 的 arg 是巢狀 code object 時，argrepr 含記憶體位址與檔名，
    改用穩定的 <CODE:co_name> 標記（巢狀內容已由 co_consts 遞迴比較涵蓋）。"""
    seq = []
    for ins in dis.get_instructions(code):
        ar = ins.argrepr
        if ins.opname == "LOAD_CONST" and hasattr(ins.argval, "co_code"):
            ar = f"<CODE:{ins.argval.co_name}>"
        seq.append((ins.opname, ar))
    return seq


def _const_key(c):
    """const 的可比較鍵；code object 以 <CODE> 標記（遞迴另比）"""
    if hasattr(c, "co_code"):
        return "<CODE>"
    return c


def compare_code(a, b, path, diffs):
    """遞迴比較兩個 code object，把差異寫入 diffs（最多保留前 5 筆）"""
    simple_fields = [
        ("co_name", a.co_name, b.co_name),
        ("co_argcount", a.co_argcount, b.co_argcount),
        ("co_posonlyargcount", a.co_posonlyargcount, b.co_posonlyargcount),
        ("co_kwonlyargcount", a.co_kwonlyargcount, b.co_kwonlyargcount),
        ("co_names", a.co_names, b.co_names),
        ("co_varnames", a.co_varnames, b.co_varnames),
        ("co_freevars", a.co_freevars, b.co_freevars),
        ("co_cellvars", a.co_cellvars, b.co_cellvars),
    ]
    for fname, va, vb in simple_fields:
        if va != vb:
            diffs.append(f"{path}: {fname} 不一致: {va!r} vs {vb!r}")
            return False

    # co_consts：結構比較（長度、非 code const 值、code 位置需遞迴）
    ca, cb = a.co_consts, b.co_consts
    ka = [_const_key(c) for c in ca]
    kb = [_const_key(c) for c in cb]
    if len(ca) != len(cb) or ka != kb:
        diffs.append(f"{path}: co_consts 結構不一致:\n    A={ka!r}\n    B={kb!r}")
        return False
    for i, (x, y) in enumerate(zip(ca, cb)):
        if hasattr(x, "co_code"):
            ok = compare_code(x, y, f"{path}.const[{i}]:<{x.co_name}>", diffs)
            if not ok:
                return False

    # 位元組碼指令序列
    ia, ib = _instr_seq(a), _instr_seq(b)
    if len(ia) != len(ib):
        diffs.append(
            f"{path}: 指令數不一致 A={len(ia)} B={len(ib)}; "
            f"A[{min(len(ia),len(ib))}:]={ia[min(len(ia),len(ib)):min(len(ia),len(ib))+3]} "
            f"B[...:]= {ib[min(len(ia),len(ib)):min(len(ia),len(ib))+3]}"
        )
        return False
    for j, (xa, xb) in enumerate(zip(ia, ib)):
        if xa != xb:
            diffs.append(
                f"{path}: 指令#{j} 不一致: A=({xa[0]}, {xa[1]!r}) B=({xb[0]}, {xb[1]!r})"
            )
            return False
    return True


def count_codes(code):
    n = 1
    for c in code.co_consts:
        if hasattr(c, "co_code"):
            n += count_codes(c)
    return n


def verify(py_path, pyc_path):
    try:
        cand = compile_source(py_path)
    except SyntaxError as e:
        return False, [f"候選源碼語法錯誤: {e}"], 0
    try:
        ref = load_pyc_code(pyc_path)
    except Exception as e:
        return False, [f"pyc 載入失敗: {e}"], 0
    diffs = []
    ok = compare_code(ref, cand, "<module>", diffs)
    return ok, diffs, count_codes(ref)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("candidate_py")
    ap.add_argument("reference_pyc")
    ap.add_argument("-q", "--quiet", action="store_true", help="只輸出 MATCH/MISMATCH")
    args = ap.parse_args()

    ok, diffs, ncode = verify(args.candidate_py, args.reference_pyc)
    if ok:
        print(f"MATCH  {args.candidate_py} <-> {args.reference_pyc} (共 {ncode} 個 code objects)")
        sys.exit(0)
    else:
        print(f"MISMATCH  {args.candidate_py} vs {args.reference_pyc}")
        if not args.quiet:
            for d in diffs[:5]:
                print("  -", d)
        sys.exit(1)


if __name__ == "__main__":
    main()
