"""Đường chạy thật của mỗi lượt, nhìn từ bên ngoài: tên tiến trình đã thấy, dòng báo lỗi, tệp báo cáo của chính engine.
Bắt chuyện "âm thầm yếu đi": engine vẫn ra bài nhưng không phải bằng lõi mạnh nhất. Dùng được cho cả GOC và DO.
Chỉ là nhãn: không đổi trạng thái, hạng hay việc so cặp. Riêng thieu_bo_giai của E06 làm lượt đó được chạy lại một lần."""
import hashlib
import json

# Tên tiến trình, hay đường dẫn chương trình, phải thấy và không được thấy. Nhân Linux cắt tên còn 15 ký tự.
PHAI = {"e03": {"nest2"}, "e01": {"nest_pgo", "nester"}, "e09": {"marker-v3"}, "e05": {"/e10/cay/nest_moi/nest"}, "e02": {"finals-nest"},
        "e07": {"bin1", "bin6"}, "e04": {"place", "nest"}, "e06": {"strip", "nest"}}
CAM = {"e04": {"c++", "g++", "cc1plus"}, "e09": {"marker"}, "e05": {"/e10/cay/cutting-plan-solver/solver/core/nest"}}


# Engine mà từ bên ngoài thấy được lúc bài có dùng đường dự phòng: trường du_phong là true hay false. Engine khác không có trường này.
THAY_DU_PHONG = {"e04", "e06", "e07", "e08"}


def bam(tep):
    with open(tep, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def chu(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def ke_cua_e08(E, so_do):
    """Có sơ đồ xếp kệ thay cho lõi giác không. Lúc đầu engine luôn xếp kệ mỗi cỡ một bộ để có ngay một kế hoạch, theo đúng thiết kế:
    sơ đồ đó chỉ tính khi còn nằm trong bài cuối."""
    bo = {}
    try:
        for p in json.loads(chu(E / "ra/ket_qua.json"))["placements"]:
            bo.setdefault(p["marker_id"], set()).add((p["size"], p["set_id"]))
    except (ValueError, KeyError, TypeError):
        pass
    cuoi = {f"{size}1" for b in bo.values() if len(b) == 1 for size, _ in b}
    nguon = {k: str(s.get("source", "")) for k, s in so_do.items()}
    return any(v.startswith("shelf") and (v != "shelf (first plan)" or k in cuoi) for k, v in nguon.items())


def xem(doi, E, ten):
    ten = set(ten)
    thieu = [f"không thấy {t}" for t in sorted(PHAI.get(doi, set()) - ten)] + [f"thấy {t}" for t in sorted(CAM.get(doi, set()) & ten)]
    loi, ra = chu(E / "nk/err.txt"), chu(E / "nk/out.txt")
    kq = {}
    if doi == "e01" and "LƯU Ý" in loi:
        thieu.append("lõi cũ hơn mã")
    if doi == "e04":  # bộ giải dự phòng nằm trong baseline/. Khung chỉ nhìn mỗi giây một lần nên có thể sót lần rất ngắn
        kq["du_phong"] = any(t.startswith("/e10/cay/baseline/") for t in ten)
    if doi == "e07":  # bộ giải mạnh hỏng thì engine báo ra stderr rồi chạy tiếp bằng bộ giải nhanh
        kq["du_phong"] = bool(loi.strip())
        if loi.strip():
            thieu.append("stderr không trống")
    if doi == "5npc" and '"mode":"free"' not in ra.replace(" ", ""):
        thieu.append("không thấy mode free")
    if doi == "e09":  # goi.py lấy phương án đầu, engine xếp nó là "ít vải nhất"
        try:
            kq["vai_m"] = json.loads(ra.strip().rsplit("\n", 1)[-1])["vai_m"]
        except (ValueError, KeyError, TypeError):
            kq["vai_m"] = []
        if kq["vai_m"] and kq["vai_m"][0] > min(kq["vai_m"]) + 1e-6:
            thieu.append("phương án đầu không ít vải nhất")
    if doi == "e08":  # lõi dựng sẵn cho AVX2; không nạp được thì tự lùi về bản chậm trên PyPI
        try:
            loi_giac = json.loads(chu(E / "ra/BC.json")).get("engine", {})
        except ValueError:
            loi_giac = {}
        if loi_giac.get("native") is not True or not str(loi_giac.get("module", "")).startswith("/e10/cay/engine/native/"):
            thieu.append("không chạy bằng lõi trong engine/native")
        if loi_giac:
            kq["du_phong"] = bool(loi_giac.get("fallback_used")) or ke_cua_e08(E, loi_giac.get("layouts", {}))
    if doi == "e06":
        try:
            bc = json.loads(chu(E / "ra/BC.json"))
        except ValueError:
            bc = {}
        co = bc.get("portfolio", {}).get("checked", {}) if isinstance(bc.get("portfolio"), dict) else {}
        if bc.get("engine") != "portfolio" or not {"b911", "rustification"} <= co.keys():
            thieu.append("không đủ hai bộ giải có kết quả")
            kq["thieu_bo_giai"] = True
        kq["du_phong"] = "thieu_bo_giai" in kq
    return kq | dict(dat=not thieu, thieu=thieu)
