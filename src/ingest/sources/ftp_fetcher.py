import os, json, ftplib, time
from src.common.config import env, env_bool

STATE_PATH="runtime/ftp_state.json"

def _load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    with open(STATE_PATH,"r",encoding="utf-8") as f:
        return json.load(f)

def _save_state(s: dict):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH,"w",encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)

def _connect():
    host = env("FTP_HOST")
    port = int(env("FTP_PORT","21"))
    user = env("FTP_USER","anonymous")
    pw = env("FTP_PASS","")
    use_tls = env_bool("FTP_TLS","false")
    ftp = ftplib.FTP_TLS() if use_tls else ftplib.FTP()
    ftp.connect(host, port, timeout=30)
    ftp.login(user, pw)
    if use_tls:
        ftp.prot_p()
    return ftp

def ftp_sync() -> list[str]:
    staging = env("NAS_STAGING_DIR","runtime/staging")
    os.makedirs(staging, exist_ok=True)
    remote_dir = env("FTP_DIR","/")

    state = _load_state()
    downloaded = []

    ftp = _connect()
    try:
        ftp.cwd(remote_dir)
        names = ftp.nlst()
        for name in names:
            # skip directories best-effort: try SIZE
            try:
                size = ftp.size(name)
            except Exception:
                continue

            mtime = None
            try:
                resp = ftp.sendcmd(f"MDTM {name}")
                # '213 YYYYMMDDHHMMSS'
                if resp.startswith("213"):
                    mtime = resp.split()[1]
            except Exception:
                pass

            key = f"{remote_dir}/{name}"
            prev = state.get(key, {})
            if prev.get("size") == size and prev.get("mtime") == mtime:
                continue

            local_path = os.path.join(staging, name)
            with open(local_path,"wb") as f:
                ftp.retrbinary(f"RETR {name}", f.write)

            state[key] = {"size": size, "mtime": mtime, "downloaded_at": int(time.time())}
            downloaded.append(local_path)

    finally:
        try: ftp.quit()
        except Exception: pass
        _save_state(state)

    return downloaded
