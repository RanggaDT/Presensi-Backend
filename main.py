import math
import os
import time
from datetime import datetime, date, time as dtime
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Depends, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import (
    create_engine, Column, String, Float, Boolean, Date, Time,
    DateTime, Integer, Text, ForeignKey
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL belum disetel di file .env")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# ============================================================================
# 1. MODEL ORM
# ============================================================================
class KaryawanDB(Base):
    __tablename__ = "karyawan"
    nip = Column(String(20), primary_key=True, index=True)
    password_hash = Column(String(255), nullable=False)
    nama_lengkap = Column(String(120), nullable=False)
    divisi = Column(String(80), nullable=False)
    jabatan = Column(String(80), nullable=False)
    tipe_karyawan = Column(String(20), default="Tetap")
    role = Column(String(20), default="karyawan")

class JadwalShiftDB(Base):
    __tablename__ = "jadwal_kerja_shift"
    id = Column(String(20), primary_key=True, index=True)
    nama_kegiatan = Column(String(150), nullable=False)
    kategori = Column(String(50), nullable=False)
    lokasi = Column(String(200), nullable=False)
    tanggal = Column(Date, nullable=False)
    jam_mulai = Column(Time, nullable=False)
    jam_selesai = Column(Time, nullable=False)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    radius_meter = Column(Float, default=50.0)
    kode_qr_basis = Column(String(30), nullable=False)
    sesi_dibuka = Column(Boolean, default=True)
    spot_check_aktif = Column(Boolean, default=False)
    topik_voting = Column(String(255), nullable=False)

class LaporanPresensiDB(Base):
    __tablename__ = "laporan_presensi"
    id_laporan = Column(String(30), primary_key=True, index=True)
    id_jadwal = Column(String(20), ForeignKey("jadwal_kerja_shift.id", ondelete="CASCADE"), nullable=False)
    nip = Column(String(20), ForeignKey("karyawan.nip", ondelete="CASCADE"), nullable=False)
    jenis = Column(String(20), default="hadir")
    status_verifikasi = Column(String(20), default="terverifikasi")
    metode = Column(String(60), nullable=False)
    waktu_masuk = Column(DateTime, nullable=False)
    waktu_keluar = Column(DateTime, nullable=True)
    latitude_user = Column(Float, nullable=False)
    longitude_user = Column(Float, nullable=False)
    jarak_meter = Column(Float, default=0.0)
    batas_radius_meter = Column(Float, default=50.0)
    catatan = Column(Text, nullable=False)
    kode_verifikasi = Column(String(20), unique=True, nullable=False)
    laporan_kinerja = Column(Text, nullable=True)
    pilihan_voting = Column(String(20), nullable=True)
    lolos_spot_check = Column(Boolean, default=False)
    ada_anomali_gps = Column(Boolean, default=False)
    poin_disiplin = Column(Integer, default=10)

# ============================================================================
# 2. UTILITAS ALGORITMA & SERIALIZER
# ============================================================================
EARTH_RADIUS = 6371000.0

def hitung_jarak_meter(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return EARTH_RADIUS * c

def fnv1a_32(text: str) -> int:
    h = 0x811C9DC5
    for ch in text:
        h ^= ord(ch)
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h

def generate_rolling_token(kode_basis: str) -> str:
    slot = int(time.time() * 1000) // 30000
    pin4 = str(fnv1a_32(f"{kode_basis}|{slot}") % 10000).zfill(4)
    return f"{kode_basis}-{pin4}"

def generate_kode_verifikasi(
    id_laporan: str, nip: str, id_jadwal: str, waktu_masuk: datetime, jarak_meter: float
) -> str:
    ms = int(waktu_masuk.timestamp() * 1000)
    payload = f"{id_laporan}|{nip}|{id_jadwal}|{ms}|{jarak_meter:.1f}"
    hex_str = f"{fnv1a_32(payload):08X}"
    return f"VER-{hex_str[:4]}-{hex_str[4:8]}"

def hitung_poin(lap: LaporanPresensiDB) -> int:
    if lap.status_verifikasi == "ditolak":
        return 0
    if lap.jenis != "hadir":
        return 2
    p = 10
    if lap.lolos_spot_check:
        p += 5
    if lap.waktu_keluar is not None and lap.laporan_kinerja:
        p += 5
    if lap.ada_anomali_gps:
        p -= 5
    return p

def serialize_laporan(lap: LaporanPresensiDB, db: Session) -> dict:
    emp = db.query(KaryawanDB).filter(KaryawanDB.nip == lap.nip).first()
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == lap.id_jadwal).first()
    return {
        "id_laporan": lap.id_laporan,
        "id_jadwal": lap.id_jadwal,
        "nama_kegiatan": shift.nama_kegiatan if shift else "-",
        "lokasi_kantor": shift.lokasi if shift else "-",
        "nip": lap.nip,
        "nama_karyawan": emp.nama_lengkap if emp else lap.nip,
        "divisi": emp.divisi if emp else "Umum",
        "jenis": lap.jenis,
        "status_verifikasi": lap.status_verifikasi,
        "metode": lap.metode,
        "waktu_masuk": lap.waktu_masuk.isoformat(),
        "waktu_keluar": lap.waktu_keluar.isoformat() if lap.waktu_keluar else None,
        "latitude_user": lap.latitude_user,
        "longitude_user": lap.longitude_user,
        "jarak_meter": lap.jarak_meter,
        "batas_radius_meter": lap.batas_radius_meter,
        "catatan": lap.catatan,
        "kode_verifikasi": lap.kode_verifikasi,
        "laporan_kinerja": lap.laporan_kinerja,
        "pilihan_voting": lap.pilihan_voting,
        "lolos_spot_check": lap.lolos_spot_check,
        "ada_anomali_gps": lap.ada_anomali_gps,
        "poin_disiplin": lap.poin_disiplin,
    }

# ============================================================================
# 3. REQUEST SCHEMAS
# ============================================================================
class LoginRequest(BaseModel):
    id_input: str
    password: str

class PresensiMasukRequest(BaseModel):
    nip: str
    id_jadwal: str
    metode: str
    latitude_user: float
    longitude_user: float
    token_qr: Optional[str] = None
    kecepatan_mps: float = 0.8

class SpotCheckRequest(BaseModel):
    latitude_user: float
    longitude_user: float
    kecepatan_mps: float = 0.8

class CheckOutRequest(BaseModel):
    latitude_user: float
    longitude_user: float
    laporan_kinerja: str = Field(..., min_length=10)
    pilihan_voting: str  # "Setuju" | "Revisi"
    kecepatan_mps: float = 0.8

class IzinRequest(BaseModel):
    nip: str
    id_jadwal: str
    jenis: str  # "izin" | "sakit"
    alasan: str = Field(..., min_length=5)

class VerifikasiIzinRequest(BaseModel):
    status_baru: str  # "terverifikasi" | "ditolak"

class CreateJadwalRequest(BaseModel):
    nama_kegiatan: str
    kategori: str = "Shift Kantor"
    lokasi: str
    tanggal: date
    jam_mulai: dtime
    jam_selesai: dtime
    latitude: float = -6.229728
    longitude: float = 106.829540
    radius_meter: float = Field(50.0, ge=10.0, le=500.0)
    topik_voting: str = "Setuju Evaluasi Operasional Hari Ini?"

class UpdateJadwalRequest(BaseModel):
    nama_kegiatan: str
    kategori: str = "Shift Kantor"
    lokasi: str
    tanggal: date
    jam_mulai: dtime
    jam_selesai: dtime
    radius_meter: float = Field(50.0, ge=10.0, le=500.0)
    topik_voting: str

class CreateKaryawanRequest(BaseModel):
    nip: str = Field(..., min_length=2, max_length=20)
    nama_lengkap: str = Field(..., min_length=2, max_length=120)
    divisi: str = Field(..., min_length=2, max_length=80)
    jabatan: str = Field(..., min_length=2, max_length=80)
    tipe_karyawan: str = "Tetap"  # "Tetap" | "Kontrak"
    password: str = "KARYAWAN2026"

class UpdateKaryawanRequest(BaseModel):
    nama_lengkap: str = Field(..., min_length=2, max_length=120)
    divisi: str = Field(..., min_length=2, max_length=80)
    jabatan: str = Field(..., min_length=2, max_length=80)
    tipe_karyawan: str = "Tetap"
    password: Optional[str] = None

class ImportCsvRequest(BaseModel):
    raw_csv: str

# ============================================================================
# 4. FASTAPI APP & ENDPOINTS
# ============================================================================
app = FastAPI(title="PresensiGPS Enterprise API (Full CRUD)", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def health_check():
    return {"status": "ok", "service": "PresensiGPS Enterprise API (Full CRUD)"}

# --- AUTH ---
@app.post("/api/auth/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(KaryawanDB).filter(KaryawanDB.nip == req.id_input.strip()).first()
    if not user or user.password_hash != req.password.strip():
        raise HTTPException(status_code=401, detail="NIP/Username atau Password salah.")
    return {
        "id": f"EMP-{user.nip}" if user.role == "karyawan" else "HRD-01",
        "nip_or_username": user.nip,
        "nama_lengkap": user.nama_lengkap,
        "divisi_atau_jabatan": f"{user.jabatan} • {user.divisi}",
        "role": user.role,
    }

# --- CRUD JADWAL SHIFT ---
@app.get("/api/jadwal")
def list_jadwal(db: Session = Depends(get_db)):
    shifts = db.query(JadwalShiftDB).order_by(JadwalShiftDB.tanggal.desc(), JadwalShiftDB.id.desc()).all()
    result = []
    for s in shifts:
        votes_rows = db.query(LaporanPresensiDB).filter(
            LaporanPresensiDB.id_jadwal == s.id,
            LaporanPresensiDB.pilihan_voting.isnot(None)
        ).all()
        suara_voting = {v.nip: v.pilihan_voting for v in votes_rows}
        result.append({
            "id": s.id,
            "nama_kegiatan": s.nama_kegiatan,
            "kategori": s.kategori,
            "lokasi": s.lokasi,
            "tanggal": s.tanggal.isoformat(),
            "jam_mulai": s.jam_mulai.strftime("%H:%M"),
            "jam_selesai": s.jam_selesai.strftime("%H:%M"),
            "latitude": s.latitude,
            "longitude": s.longitude,
            "radius_meter": s.radius_meter,
            "kode_qr_basis": s.kode_qr_basis,
            "kode_qr_aktif": generate_rolling_token(s.kode_qr_basis),
            "sesi_dibuka": s.sesi_dibuka,
            "spot_check_aktif": s.spot_check_aktif,
            "topik_voting": s.topik_voting,
            "suara_voting": suara_voting,
        })
    return result

@app.post("/api/admin/jadwal")
def create_jadwal(req: CreateJadwalRequest, db: Session = Depends(get_db)):
    if req.tanggal < date.today():
        raise HTTPException(status_code=400, detail="Tanggal tidak boleh di masa lalu.")
    if req.jam_selesai <= req.jam_mulai:
        raise HTTPException(status_code=400, detail="Jam selesai wajib setelah jam mulai.")

    # Generate ID unik yang aman meskipun ada shift sebelumnya yang dihapus
    existing_ids = [r[0] for r in db.query(JadwalShiftDB.id).all()]
    max_num = 0
    for eid in existing_ids:
        if eid.startswith("SHF-") and eid[4:].isdigit():
            max_num = max(max_num, int(eid[4:]))
    id_baru = f"SHF-{max_num + 1:02d}"

    shift = JadwalShiftDB(
        id=id_baru,
        nama_kegiatan=req.nama_kegiatan.strip(),
        kategori=req.kategori.strip(),
        lokasi=req.lokasi.strip(),
        tanggal=req.tanggal,
        jam_mulai=req.jam_mulai,
        jam_selesai=req.jam_selesai,
        latitude=req.latitude,
        longitude=req.longitude,
        radius_meter=req.radius_meter,
        kode_qr_basis=f"QR-{id_baru}",
        topik_voting=req.topik_voting.strip(),
    )
    db.add(shift)
    db.commit()
    return {"message": "Jadwal berhasil diterbitkan", "id": id_baru}

@app.put("/api/admin/jadwal/{id_jadwal}")
def update_jadwal(id_jadwal: str, req: UpdateJadwalRequest, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == id_jadwal).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    if req.jam_selesai <= req.jam_mulai:
        raise HTTPException(status_code=400, detail="Jam selesai wajib setelah jam mulai.")

    shift.nama_kegiatan = req.nama_kegiatan.strip()
    shift.kategori = req.kategori.strip()
    shift.lokasi = req.lokasi.strip()
    shift.tanggal = req.tanggal
    shift.jam_mulai = req.jam_mulai
    shift.jam_selesai = req.jam_selesai
    shift.radius_meter = req.radius_meter
    shift.topik_voting = req.topik_voting.strip()
    db.commit()
    return {"message": "Jadwal berhasil diperbarui", "id": id_jadwal}

@app.delete("/api/admin/jadwal/{id_jadwal}")
def delete_jadwal(id_jadwal: str, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == id_jadwal).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    db.query(LaporanPresensiDB).filter(LaporanPresensiDB.id_jadwal == id_jadwal).delete()
    db.delete(shift)
    db.commit()
    return {"message": "Jadwal berhasil dihapus", "id": id_jadwal}

@app.patch("/api/admin/jadwal/{id_jadwal}/toggle-sesi")
def toggle_sesi(id_jadwal: str, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == id_jadwal).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    shift.sesi_dibuka = not shift.sesi_dibuka
    db.commit()
    return {"id": id_jadwal, "sesi_dibuka": shift.sesi_dibuka}

@app.patch("/api/admin/jadwal/{id_jadwal}/toggle-spotcheck")
def toggle_spotcheck(id_jadwal: str, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == id_jadwal).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    shift.spot_check_aktif = not shift.spot_check_aktif
    db.commit()
    return {"id": id_jadwal, "spot_check_aktif": shift.spot_check_aktif}

# --- CRUD PRESENSI, SPOT-CHECK, CHECK-OUT & IZIN ---
@app.get("/api/presensi")
def list_presensi(nip: Optional[str] = Query(None), db: Session = Depends(get_db)):
    q = db.query(LaporanPresensiDB)
    if nip:
        q = q.filter(LaporanPresensiDB.nip == nip)
    rows = q.order_by(LaporanPresensiDB.waktu_masuk.desc()).all()
    return [serialize_laporan(r, db) for r in rows]

@app.post("/api/presensi/masuk")
def presensi_masuk(req: PresensiMasukRequest, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == req.id_jadwal).first()
    if not shift or not shift.sesi_dibuka:
        raise HTTPException(status_code=400, detail="Jadwal tidak ditemukan atau sesi ditutup.")

    existing = db.query(LaporanPresensiDB).filter(
        LaporanPresensiDB.nip == req.nip,
        LaporanPresensiDB.id_jadwal == req.id_jadwal
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Anda sudah tercatat pada jadwal ini.")

    if req.kecepatan_mps > 35.0:
        raise HTTPException(status_code=400, detail="Anomali koordinat terdeteksi (Indikasi Fake GPS).")

    jarak = hitung_jarak_meter(shift.latitude, shift.longitude, req.latitude_user, req.longitude_user)
    if jarak > shift.radius_meter:
        raise HTTPException(status_code=400, detail=f"Di luar radius >{int(shift.radius_meter)}m ({jarak:.1f}m).")

    if "QR" in req.metode.upper():
        token_aktif = generate_rolling_token(shift.kode_qr_basis)
        if not req.token_qr or req.token_qr.strip() != token_aktif:
            raise HTTPException(status_code=400, detail="Token Rolling QR kedaluwarsa atau salah.")

    now = datetime.now()
    id_lap = f"LP-{int(now.timestamp() * 1000) % 100000}"
    sig = generate_kode_verifikasi(id_lap, req.nip, req.id_jadwal, now, jarak)

    lap = LaporanPresensiDB(
        id_laporan=id_lap,
        id_jadwal=req.id_jadwal,
        nip=req.nip,
        jenis="hadir",
        status_verifikasi="terverifikasi",
        metode=req.metode,
        waktu_masuk=now,
        latitude_user=req.latitude_user,
        longitude_user=req.longitude_user,
        jarak_meter=round(jarak, 2),
        batas_radius_meter=shift.radius_meter,
        catatan=f"Dalam radius ({jarak:.1f}m / Maks {int(shift.radius_meter)}m)",
        kode_verifikasi=sig,
        ada_anomali_gps=False,
        poin_disiplin=10,
    )
    db.add(lap)
    db.commit()
    return {"message": "Presensi berhasil tercatat", "id_laporan": id_lap, "kode_verifikasi": sig, "poin": lap.poin_disiplin}

@app.post("/api/presensi/{id_laporan}/spot-check")
def konfirmasi_spot_check(id_laporan: str, req: SpotCheckRequest, db: Session = Depends(get_db)):
    lap = db.query(LaporanPresensiDB).filter(LaporanPresensiDB.id_laporan == id_laporan).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Laporan tidak ditemukan.")
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == lap.id_jadwal).first()

    if req.kecepatan_mps > 35.0:
        raise HTTPException(status_code=400, detail="Gagal: Anomali Fake GPS aktif.")
    jarak = hitung_jarak_meter(shift.latitude, shift.longitude, req.latitude_user, req.longitude_user)
    if jarak > shift.radius_meter:
        raise HTTPException(status_code=400, detail=f"Gagal Uji Petik: Di luar radius ({jarak:.1f}m).")

    lap.lolos_spot_check = True
    lap.poin_disiplin = hitung_poin(lap)
    db.commit()
    return {"message": "Uji Petik terverifikasi (+5 Poin)", "poin": lap.poin_disiplin}

@app.post("/api/presensi/{id_laporan}/checkout")
def checkout_presensi(id_laporan: str, req: CheckOutRequest, db: Session = Depends(get_db)):
    lap = db.query(LaporanPresensiDB).filter(LaporanPresensiDB.id_laporan == id_laporan).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Data laporan tidak ditemukan.")
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == lap.id_jadwal).first()

    if req.kecepatan_mps > 35.0:
        raise HTTPException(status_code=400, detail="Anomali lokasi masih aktif.")
    jarak = hitung_jarak_meter(shift.latitude, shift.longitude, req.latitude_user, req.longitude_user)
    if jarak > shift.radius_meter:
        raise HTTPException(status_code=400, detail=f"Gagal Check-Out: Di luar radius ({jarak:.1f}m).")

    lap.waktu_keluar = datetime.now()
    lap.laporan_kinerja = req.laporan_kinerja.strip()
    lap.pilihan_voting = req.pilihan_voting
    lap.poin_disiplin = hitung_poin(lap)
    db.commit()
    return {"message": "Check-Out & laporan kinerja tersimpan", "poin": lap.poin_disiplin}

@app.post("/api/presensi/izin")
def ajukan_izin(req: IzinRequest, db: Session = Depends(get_db)):
    shift = db.query(JadwalShiftDB).filter(JadwalShiftDB.id == req.id_jadwal).first()
    if not shift or not shift.sesi_dibuka:
        raise HTTPException(status_code=400, detail="Sesi sudah ditutup.")

    now = datetime.now()
    id_lap = f"IZN-{int(now.timestamp() * 1000) % 100000}"
    sig = generate_kode_verifikasi(id_lap, req.nip, req.id_jadwal, now, 0.0)

    lap = LaporanPresensiDB(
        id_laporan=id_lap,
        id_jadwal=req.id_jadwal,
        nip=req.nip,
        jenis=req.jenis,
        status_verifikasi="menungguAdmin",
        metode="Pengajuan Sakit" if req.jenis == "sakit" else "Pengajuan Izin",
        waktu_masuk=now,
        latitude_user=shift.latitude,
        longitude_user=shift.longitude,
        jarak_meter=0.0,
        batas_radius_meter=shift.radius_meter,
        catatan=req.alasan.strip(),
        kode_verifikasi=sig,
        poin_disiplin=2,
    )
    db.add(lap)
    db.commit()
    return {"message": "Pengajuan izin dikirim ke HRD", "id_laporan": id_lap, "kode_verifikasi": sig}

@app.patch("/api/admin/presensi/{id_laporan}/verifikasi")
def verifikasi_izin(id_laporan: str, req: VerifikasiIzinRequest, db: Session = Depends(get_db)):
    lap = db.query(LaporanPresensiDB).filter(LaporanPresensiDB.id_laporan == id_laporan).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Laporan tidak ditemukan.")
    lap.status_verifikasi = req.status_baru
    lap.poin_disiplin = hitung_poin(lap)
    db.commit()
    return {"id_laporan": id_laporan, "status_verifikasi": lap.status_verifikasi, "poin": lap.poin_disiplin}

@app.delete("/api/admin/presensi/{id_laporan}")
def delete_presensi(id_laporan: str, db: Session = Depends(get_db)):
    lap = db.query(LaporanPresensiDB).filter(LaporanPresensiDB.id_laporan == id_laporan).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Laporan presensi tidak ditemukan.")
    db.delete(lap)
    db.commit()
    return {"message": "Laporan presensi berhasil dihapus", "id_laporan": id_laporan}

# --- CRUD KARYAWAN ---
@app.get("/api/admin/karyawan")
def list_karyawan(db: Session = Depends(get_db)):
    return db.query(KaryawanDB).filter(KaryawanDB.role == "karyawan").order_by(KaryawanDB.nip.asc()).all()

@app.post("/api/admin/karyawan")
def create_karyawan(req: CreateKaryawanRequest, db: Session = Depends(get_db)):
    nip_clean = req.nip.strip()
    if db.query(KaryawanDB).filter(KaryawanDB.nip == nip_clean).first():
        raise HTTPException(status_code=409, detail=f"NIP {nip_clean} sudah terdaftar.")
    emp = KaryawanDB(
        nip=nip_clean,
        password_hash=req.password.strip() or "KARYAWAN2026",
        nama_lengkap=req.nama_lengkap.strip(),
        divisi=req.divisi.strip(),
        jabatan=req.jabatan.strip(),
        tipe_karyawan=req.tipe_karyawan if req.tipe_karyawan in ("Tetap", "Kontrak") else "Tetap",
        role="karyawan",
    )
    db.add(emp)
    db.commit()
    return {"message": "Karyawan berhasil ditambahkan", "nip": nip_clean}

@app.put("/api/admin/karyawan/{nip}")
def update_karyawan(nip: str, req: UpdateKaryawanRequest, db: Session = Depends(get_db)):
    emp = db.query(KaryawanDB).filter(KaryawanDB.nip == nip, KaryawanDB.role == "karyawan").first()
    if not emp:
        raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan.")
    emp.nama_lengkap = req.nama_lengkap.strip()
    emp.divisi = req.divisi.strip()
    emp.jabatan = req.jabatan.strip()
    if req.tipe_karyawan in ("Tetap", "Kontrak"):
        emp.tipe_karyawan = req.tipe_karyawan
    if req.password and req.password.strip():
        emp.password_hash = req.password.strip()
    db.commit()
    return {"message": "Data karyawan berhasil diperbarui", "nip": nip}

@app.delete("/api/admin/karyawan/{nip}")
def delete_karyawan(nip: str, db: Session = Depends(get_db)):
    emp = db.query(KaryawanDB).filter(KaryawanDB.nip == nip, KaryawanDB.role == "karyawan").first()
    if not emp:
        raise HTTPException(status_code=404, detail="Karyawan tidak ditemukan.")
    db.query(LaporanPresensiDB).filter(LaporanPresensiDB.nip == nip).delete()
    db.delete(emp)
    db.commit()
    return {"message": "Karyawan berhasil dihapus", "nip": nip}

@app.post("/api/admin/karyawan/import-csv")
def import_karyawan_csv(req: ImportCsvRequest, db: Session = Depends(get_db)):
    added = 0
    for line in req.raw_csv.splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 4 or "nip" in cols[0].lower():
            continue
        if db.query(KaryawanDB).filter(KaryawanDB.nip == cols[0]).first():
            continue
        db.add(KaryawanDB(
            nip=cols[0],
            password_hash="KARYAWAN2026",
            nama_lengkap=cols[1],
            divisi=cols[2],
            jabatan=cols[3],
        ))
        added += 1
    db.commit()
    return {"added": added}

# --- AUDIT BUKTI ---
@app.get("/api/audit/{kode}")
def audit_bukti(kode: str, db: Session = Depends(get_db)):
    clean = kode.strip().upper()
    lap = db.query(LaporanPresensiDB).filter(
        (LaporanPresensiDB.kode_verifikasi == clean) | (LaporanPresensiDB.id_laporan == clean)
    ).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Kode verifikasi tidak valid atau tidak ditemukan.")
    return {"valid": True, "data": serialize_laporan(lap, db)}
