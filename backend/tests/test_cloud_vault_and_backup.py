"""Testes do Cofre Criptografado AES-256-GCM 24/7, Anti-Wipe, Merge e Exportação ZIP Isolada."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
import sqlite3
import zipfile
from pathlib import Path

import pytest

from conftest import register_and_headers
from services.cloud_vault import CloudVaultManager
from services.vault_crypto import (
    decrypt_vault_blob,
    encrypt_vault_blob,
    merge_missing_users_sqlite,
)


class FakeGitHubVaultTransport:
    """Simulador fiel da Git Data API do GitHub para validar sync/restore/anti-wipe sem rede."""

    def __init__(self):
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, list[dict]] = {}
        self.commits: dict[str, dict] = {}
        self.refs: dict[str, str] = {}

    def __call__(self, method: str, url: str, headers=None, data=None, timeout=30.0):
        path = url.split("https://api.github.com/repos/owner/mf-vault", 1)[-1]
        body = json.loads(data.decode("utf-8")) if data else {}

        if method == "GET" and path == "":
            return 200, {}, json.dumps({"full_name": "owner/mf-vault", "private": True}).encode()

        if method == "GET" and path.startswith("/git/ref/heads/"):
            branch = path.split("/git/ref/heads/", 1)[1]
            if branch not in self.refs:
                return 404, {}, b"{}"
            return 200, {}, json.dumps({"object": {"sha": self.refs[branch]}}).encode()

        if method == "GET" and path.startswith("/git/commits/"):
            sha = path.split("/git/commits/", 1)[1]
            return 200, {}, json.dumps(self.commits[sha]).encode()

        if method == "GET" and path.startswith("/git/trees/"):
            sha = path.split("/git/trees/", 1)[1].split("?")[0]
            return 200, {}, json.dumps({"tree": self.trees[sha]}).encode()

        if method == "GET" and path.startswith("/git/blobs/"):
            sha = path.split("/git/blobs/", 1)[1]
            return 200, {}, json.dumps({"content": base64.b64encode(self.blobs[sha]).decode()}).encode()

        if method == "POST" and path == "/git/blobs":
            raw = base64.b64decode(body["content"])
            sha = hashlib.sha1(raw).hexdigest()
            self.blobs[sha] = raw
            return 201, {}, json.dumps({"sha": sha}).encode()

        if method == "POST" and path == "/git/trees":
            sha = hashlib.sha1(json.dumps(body["tree"], sort_keys=True).encode()).hexdigest()
            self.trees[sha] = body["tree"]
            return 201, {}, json.dumps({"sha": sha}).encode()

        if method == "POST" and path == "/git/commits":
            sha = hashlib.sha1(f"{body['tree']}:{body['message']}:{len(self.commits)}".encode()).hexdigest()
            self.commits[sha] = {
                "sha": sha,
                "tree": {"sha": body["tree"]},
                "parents": [{"sha": p} for p in body.get("parents", [])],
            }
            return 201, {}, json.dumps({"sha": sha}).encode()

        if method == "POST" and path == "/git/refs":
            branch = body["ref"].replace("refs/heads/", "")
            self.refs[branch] = body["sha"]
            return 201, {}, json.dumps({"ref": body["ref"]}).encode()

        if method == "PATCH" and path.startswith("/git/refs/heads/"):
            branch = path.split("/git/refs/heads/", 1)[1]
            self.refs[branch] = body["sha"]
            return 200, {}, json.dumps({"object": {"sha": body["sha"]}}).encode()

        return 404, {}, b"{}"


def test_aes_gcm_vault_crypto_roundtrip_and_tamper():
    key = secrets.token_bytes(32)
    plain = b"SQLite payload confidencial Minha Financeira"
    enc = encrypt_vault_blob(plain, key)
    assert enc[:4] == b"MFV1"
    assert decrypt_vault_blob(enc, key) == plain

    # Adulteração de 1 byte deve falhar autenticação GCM
    tampered = bytearray(enc)
    tampered[-1] ^= 0xFF
    with pytest.raises(Exception):
        decrypt_vault_blob(bytes(tampered), key)


def test_vault_sync_container_wipe_restore_and_anti_wipe(tmp_path: Path):
    transport = FakeGitHubVaultTransport()
    aes_hex = secrets.token_hex(32)

    # 1. Container A cria banco com 1 usuário e sincroniza no cofre criptografado
    dir_a = tmp_path / "container_a"
    db_a = dir_a / "minha_financeira.db"
    dir_a.mkdir()
    conn = sqlite3.connect(str(db_a))
    conn.execute("CREATE TABLE usuarios (id INTEGER PRIMARY KEY, nome TEXT, username TEXT, senha_hash TEXT, tema_preferido TEXT)")
    conn.execute("INSERT INTO usuarios VALUES (1, 'Thiago', 'thiago', 'hash1', 'dark')")
    conn.commit()
    conn.close()

    mgr_a = CloudVaultManager(data_dir=dir_a, db_path=db_a, http_transport=transport, is_cloud_container=True)
    mgr_a.hydrate_vault(github_token="ghp_testtoken123456789", repo="owner/mf-vault", aes_key=aes_hex)
    sync_res = mgr_a.sync_now(force=True, reason="test_seed")
    assert sync_res["ok"] is True
    assert sync_res["revision"] >= 1

    # 2. Container B sobe zerado (restart do Render) e restaura 100% do cofre
    dir_b = tmp_path / "container_b"
    db_b = dir_b / "minha_financeira.db"
    dir_b.mkdir()
    mgr_b = CloudVaultManager(data_dir=dir_b, db_path=db_b, http_transport=transport, is_cloud_container=True)
    mgr_b.vault_credentials = {
        "github_token": "ghp_testtoken123456789",
        "repo": "owner/mf-vault",
        "aes_key": aes_hex,
        "branch": "main",
        "auto_sync_enabled": True,
    }
    rest = mgr_b.restore_from_vault(force=False, on_boot=True)
    assert rest["ok"] is True
    assert rest["db_restored"] is True
    assert rest["counts"]["usuarios"] == 1

    # 3. Proteção Anti-Wipe: container C com banco vazio NÃO pode sobrescrever cofre com usuários
    dir_c = tmp_path / "container_c"
    db_c = dir_c / "minha_financeira.db"
    dir_c.mkdir()
    c_conn = sqlite3.connect(str(db_c))
    c_conn.execute("CREATE TABLE usuarios (id INTEGER PRIMARY KEY, nome TEXT, username TEXT, senha_hash TEXT, tema_preferido TEXT)")
    c_conn.commit()
    c_conn.close()

    mgr_c = CloudVaultManager(data_dir=dir_c, db_path=db_c, http_transport=transport, is_cloud_container=True)
    mgr_c.vault_credentials = dict(mgr_b.vault_credentials)
    blocked = mgr_c.sync_now(force=False, reason="accidental_empty")
    assert blocked["ok"] is False
    assert blocked["blocked_anti_wipe"] is True

    # Mesmo force=True (ex.: botão manual "Sincronizar Agora") NÃO pode sobrescrever cofre populado com banco vazio!
    blocked_force = mgr_c.sync_now(force=True, reason="manual_user_sync")
    assert blocked_force["ok"] is False
    assert blocked_force["blocked_anti_wipe"] is True

    # E quando _boot_restore_failed=True, sync_now(force=True) tenta restaurar primeiro em vez de apagar o cofre
    mgr_c._boot_restore_failed = True
    recovered = mgr_c.sync_now(force=True, reason="manual_user_sync")
    assert recovered["ok"] is True
    assert recovered["action"] == "restored_after_boot_retry"
    assert recovered["counts"]["usuarios"] == 1


def test_per_user_isolated_backup_zip_and_hydrate_auth(client, tmp_path: Path, monkeypatch):
    h_a = register_and_headers(client, "User A", "user_a")
    h_b = register_and_headers(client, "User B", "user_b")

    client.post(
        "/api/caixa",
        headers=h_a,
        json={"tipo": "entrada", "descricao": "Segredo A", "categoria": "Uber / App", "valor": 300.0, "data": "2026-05-10"},
    )
    client.post(
        "/api/caixa",
        headers=h_b,
        json={"tipo": "entrada", "descricao": "Segredo B", "categoria": "Salário", "valor": 9999.0, "data": "2026-05-10"},
    )

    # Exporta backup ZIP do User A -> deve conter APENAS User A e 1 lançamento
    resp_zip = client.get("/api/cloud/backup/export", headers=h_a)
    assert resp_zip.status_code == 200
    assert resp_zip.headers["content-type"] == "application/zip"

    zf = zipfile.ZipFile(io.BytesIO(resp_zip.content))
    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["counts"]["usuarios"] == 1
    assert manifest["counts"]["caixa_lancamentos"] == 1

    extracted_db = tmp_path / "extracted_a.db"
    extracted_db.write_bytes(zf.read("minha_financeira.db"))
    conn = sqlite3.connect(str(extracted_db))
    users = [r[0] for r in conn.execute("SELECT username FROM usuarios").fetchall()]
    descs = [r[0] for r in conn.execute("SELECT descricao FROM caixa_lancamentos").fetchall()]
    conn.close()
    assert users == ["user_a"]
    assert descs == ["Segredo A"]

    # Validação de segredo de hidratação
    monkeypatch.setenv("CLOUD_VAULT_HYDRATE_SECRET", "segredo-super-forte-123")
    bad_hyd = client.post(
        "/cloud/vault/hydrate",
        json={
            "hydrate_secret": "segredo-errado-000",
            "github_token": "ghp_1234567890",
            "repo": "owner/vault",
            "aes_key": "a" * 64,
        },
    )
    assert bad_hyd.status_code == 403


def test_merge_missing_users_remaps_foreign_keys(tmp_path: Path):
    base_db = tmp_path / "base.db"
    extra_db = tmp_path / "extra.db"
    schema = """
        CREATE TABLE usuarios (id INTEGER PRIMARY KEY, nome TEXT, username TEXT UNIQUE, senha_hash TEXT, tema_preferido TEXT);
        CREATE TABLE caixa_lancamentos (id INTEGER PRIMARY KEY, usuario_id INTEGER, tipo TEXT, descricao TEXT, categoria TEXT, valor_centavos INTEGER, data TEXT, forma_pagamento TEXT, observacao TEXT, origem_tipo TEXT, origem_ref_id INTEGER);
        CREATE TABLE modulos_divida (id INTEGER PRIMARY KEY, usuario_id INTEGER, nome TEXT, descricao TEXT, cor_hex TEXT, dia_fechamento INTEGER, dia_vencimento INTEGER, limite_centavos INTEGER, ativo INTEGER);
        CREATE TABLE modulo_compras (id INTEGER PRIMARY KEY, usuario_id INTEGER, modulo_id INTEGER, descricao TEXT, categoria TEXT, data_compra TEXT, valor_total_centavos INTEGER, parcelas_total INTEGER, competencia_inicial TEXT, observacao TEXT);
    """
    for dbp, uname, mod_name in ((base_db, "base_user", "Thiago"), (extra_db, "new_user", "Seu Luiz")):
        c = sqlite3.connect(str(dbp))
        c.executescript(schema)
        c.execute("INSERT INTO usuarios VALUES (1, ?, ?, 'h', 'dark')", (uname, uname))
        c.execute("INSERT INTO modulos_divida VALUES (1, 1, ?, '', '#10B981', 10, 18, 0, 1)", (mod_name,))
        c.execute("INSERT INTO modulo_compras VALUES (1, 1, 1, 'Compra X', 'Dívidas', '2026-05-01', 10000, 2, '2026-05', '')")
        c.execute("INSERT INTO caixa_lancamentos VALUES (1, 1, 'saida', 'Pag Mod', 'Dívidas', 5000, '2026-05-18', 'PIX', '', 'modulo_divida', 1)")
        c.commit()
        c.close()

    merged = merge_missing_users_sqlite(base_db, extra_db)
    assert merged == 1

    c = sqlite3.connect(str(base_db))
    users = c.execute("SELECT id, username FROM usuarios ORDER BY id").fetchall()
    mods = c.execute("SELECT id, usuario_id, nome FROM modulos_divida ORDER BY id").fetchall()
    compras = c.execute("SELECT id, usuario_id, modulo_id FROM modulo_compras ORDER BY id").fetchall()
    caixas = c.execute("SELECT id, usuario_id, origem_tipo, origem_ref_id FROM caixa_lancamentos ORDER BY id").fetchall()
    c.close()

    assert users == [(1, "base_user"), (2, "new_user")]
    assert mods == [(1, 1, "Thiago"), (2, 2, "Seu Luiz")]
    assert compras == [(1, 1, 1), (2, 2, 2)]
    assert caixas == [(1, 1, "modulo_divida", 1), (2, 2, "modulo_divida", 2)]


def test_local_desktop_rolling_backups_zip_restore_and_isolation(client, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLOUD_CONTAINER", "0")
    monkeypatch.setenv("MINHA_FINANCEIRA_DESKTOP_MODE", "1")

    h_a = register_and_headers(client, "Thiago Local", "thiago_pc")
    h_b = register_and_headers(client, "Outro Perfil", "outro_pc")

    # Lançamentos User A: +R$ 100 Uber, -R$ 20 Mercado, Conta, Cartão e Módulo Dívida (Seu Luiz)
    assert client.post(
        "/api/caixa",
        headers=h_a,
        json={"tipo": "entrada", "descricao": "Corridas Uber", "categoria": "Uber / App", "valor": 100.0, "data": "2026-05-10"},
    ).status_code == 201
    assert client.post(
        "/api/caixa",
        headers=h_a,
        json={"tipo": "saida", "descricao": "Mercado Bairro", "categoria": "Mercado", "valor": 20.0, "data": "2026-05-10"},
    ).status_code == 201

    conta_r = client.post(
        "/api/contas",
        headers=h_a,
        json={"nome": "Internet Fibra", "categoria": "Moradia", "tipo": "fixa", "valor": 120.0, "dia_vencimento": 15, "competencia_inicio": "2026-05"},
    )
    assert conta_r.status_code == 201
    conta_id = conta_r.json()["id"]
    assert client.post(
        f"/api/contas/{conta_id}/pagar",
        headers=h_a,
        json={"competencia": "2026-05", "lancar_no_caixa": True, "data_pagamento": "2026-05-15"},
    ).status_code == 200

    mod_r = client.post(
        "/api/modulos-divida",
        headers=h_a,
        json={"nome": "Seu Luiz", "descricao": "Acerto mensal", "cor_hex": "#10B981", "dia_fechamento": 10, "dia_vencimento": 20, "limite": 2000.0},
    )
    assert mod_r.status_code == 201
    mod_id = mod_r.json()["id"]
    assert client.post(
        f"/api/modulos-divida/{mod_id}/compras",
        headers=h_a,
        json={"descricao": "Peças Carro", "categoria": "Dívidas", "data_compra": "2026-05-05", "valor": 300.0, "parcelas_total": 3},
    ).status_code == 201

    # Dados do User B (não podem ser afetados pelo restore do User A)
    assert client.post(
        "/api/caixa",
        headers=h_b,
        json={"tipo": "entrada", "descricao": "Reserva Intacta B", "categoria": "Salário", "valor": 5500.0, "data": "2026-05-10"},
    ).status_code == 201

    # Flush local + verificação de rolling backup automático no disco
    flush_r = client.post("/api/cloud/local-flush")
    assert flush_r.status_code == 200
    st = client.get("/api/cloud/status", headers=h_a).json()
    assert st["local_persistence_ok"] is True
    assert st["local_backup_count"] >= 1
    assert st["last_local_backup_iso"] is not None

    # Exporta .zip isolado do User A
    zip_resp = client.get("/api/cloud/backup/export", headers=h_a)
    assert zip_resp.status_code == 200
    backup_zip_bytes = zip_resp.content

    # Simula exclusão acidental de todos os dados do User A
    for item in client.get("/api/caixa?competencia=2026-05", headers=h_a).json()["itens"]:
        client.delete(f"/api/caixa/{item['id']}", headers=h_a)
    client.delete(f"/api/contas/{conta_id}", headers=h_a)
    client.delete(f"/api/modulos-divida/{mod_id}", headers=h_a)
    assert len(client.get("/api/caixa?competencia=2026-05", headers=h_a).json()["itens"]) == 0
    assert len(client.get("/api/modulos-divida?competencia=2026-05", headers=h_a).json()["itens"]) == 0

    # Tentativa de restore com arquivo inválido deve retornar 400 sem quebrar nada
    bad_res = client.post(
        "/api/cloud/backup/restore",
        headers=h_a,
        files={"file": ("corrompido.zip", b"nao-eh-um-zip-valido" * 10, "application/zip")},
    )
    assert bad_res.status_code == 400

    # Restaura o .zip legítimo do User A com 1 clique
    restore_res = client.post(
        "/api/cloud/backup/restore",
        headers=h_a,
        files={"file": ("minha_financeira_thiago.zip", backup_zip_bytes, "application/zip")},
    )
    assert restore_res.status_code == 200, restore_res.text
    rc = restore_res.json()["restored_counts"]
    assert rc["caixa_lancamentos"] == 3  # +100, -20 e baixa automática da conta de -120
    assert rc["contas_vencer"] == 1
    assert rc["conta_pagamentos"] == 1
    assert rc["modulos_divida"] == 1
    assert rc["modulo_compras"] == 1

    # Confirma que os dados do User A voltaram íntegros E o User B permaneceu 100% intacto
    caixa_a = client.get("/api/caixa?competencia=2026-05", headers=h_a).json()
    assert caixa_a["resumo_mensal"]["entrou"] == 100.0
    assert caixa_a["resumo_mensal"]["saiu"] == 140.0
    mods_a = client.get("/api/modulos-divida?competencia=2026-05", headers=h_a).json()["itens"]
    assert len(mods_a) == 1 and mods_a[0]["nome"] == "Seu Luiz"

    caixa_b = client.get("/api/caixa?competencia=2026-05", headers=h_b).json()
    assert len(caixa_b["itens"]) == 1
    assert caixa_b["itens"][0]["descricao"] == "Reserva Intacta B"


def test_boot_auto_recovery_from_local_rolling_backup(tmp_path: Path):
    data_dir = tmp_path / "dados_pc"
    db_path = data_dir / "minha_financeira.db"
    data_dir.mkdir()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE usuarios (id INTEGER PRIMARY KEY, nome TEXT, username TEXT, senha_hash TEXT, tema_preferido TEXT)")
    conn.execute("INSERT INTO usuarios VALUES (1, 'Thiago', 'thiago', 'h', 'dark')")
    conn.commit()
    conn.close()

    mgr = CloudVaultManager(data_dir=data_dir, db_path=db_path, is_cloud_container=False)
    bkp = mgr.create_local_rolling_backup(reason="manual_test", force_history=True)
    assert bkp["ok"] is True

    # 1. Corrompe o banco principal + deixa sidecars -wal/-shm sujos -> auto-recupera e limpa sidecars
    Path(f"{db_path}-wal").write_bytes(b"corrupted-wal-frames" * 40)
    Path(f"{db_path}-shm").write_bytes(b"corrupted-shm-frames" * 40)
    db_path.write_bytes(b"corrupted-header")
    recovered = mgr.ensure_local_db_integrity_on_boot()
    assert recovered is True
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()

    chk = sqlite3.connect(str(db_path))
    rows = chk.execute("SELECT username FROM usuarios").fetchall()
    chk.close()
    assert rows == [("thiago",)]

    # 2. Se o banco local for acidentalmente recriado vazio (0 usuários) enquanto o backup local possui perfis:
    #    - create_local_rolling_backup bloqueia sobrescrita destrutiva (anti-wipe local)
    #    - ensure_local_db_integrity_on_boot recupera os perfis automaticamente no boot
    db_path.unlink()
    empty_conn = sqlite3.connect(str(db_path))
    empty_conn.execute("CREATE TABLE usuarios (id INTEGER PRIMARY KEY, nome TEXT, username TEXT, senha_hash TEXT, tema_preferido TEXT)")
    empty_conn.commit()
    empty_conn.close()

    blocked_local = mgr.create_local_rolling_backup(reason="desktop_flush")
    assert blocked_local["ok"] is False
    assert blocked_local["blocked_local_anti_wipe"] is True

    recovered_empty = mgr.ensure_local_db_integrity_on_boot()
    assert recovered_empty is True
    chk2 = sqlite3.connect(str(db_path))
    rows2 = chk2.execute("SELECT username FROM usuarios").fetchall()
    chk2.close()
    assert rows2 == [("thiago",)]


def test_backup_zip_preserves_isolated_user_uploads_and_blocks_traversal(client):
    import database

    h_a = register_and_headers(client, "Thiago Uploads", "thiago_up")
    me_a = client.get("/api/auth/me", headers=h_a).json()
    uid_a = me_a["id"]

    user_up_dir = database.UPLOADS_DIR / f"user_{uid_a}"
    user_up_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = user_up_dir / "comprovantes" / "pix_uber.txt"
    receipt_file.parent.mkdir(parents=True, exist_ok=True)
    receipt_file.write_bytes(b"COMPROVANTE-PIX-100")

    zip_bytes = client.get("/api/cloud/backup/export", headers=h_a).content
    receipt_file.unlink()
    assert not receipt_file.exists()

    # Injeta tentativa maliciosa de path traversal no .zip para garantir bloqueio
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zin, zipfile.ZipFile(
        tampered_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("uploads/../../escape.txt", b"NAO-DEVE-GRAVAR")

    res = client.post(
        "/api/cloud/backup/restore",
        headers=h_a,
        files={"file": ("bkp.zip", tampered_buf.getvalue(), "application/zip")},
    )
    assert res.status_code == 200
    assert res.json()["restored_uploads"] == 1
    assert receipt_file.read_bytes() == b"COMPROVANTE-PIX-100"
    assert not (database.DATA_DIR / "escape.txt").exists()
