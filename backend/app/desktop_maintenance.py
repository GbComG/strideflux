"""Maintenance operations for the desktop application and Start menu."""

from pathlib import Path

from app.desktop_brand import BRAND_NAME, BRAND_ZH

from app.services.backup_service import BackupError, create_backup, restore_backup


def profile_database(root: Path) -> Path:
    return root / "data" / "runnerdata.db"


def backup_profile(root: Path, directory: Path):
    source = profile_database(root)
    # The desktop user has explicitly selected Export and the destination.
    return create_backup(source, directory, label="desktop", formal_db_path=source, confirm_formal=True)


def restore_profile(source: Path, destination: Path, current_root: Path):
    target = destination.resolve()
    if target == current_root.resolve() or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise BackupError("DESTINATION_NOT_EMPTY", "请选择新的空文件夹。")
    database = profile_database(target)
    database.parent.mkdir(parents=True)
    try:
        return restore_backup(source, database, active_db_path=profile_database(current_root))
    except (BackupError, OSError):
        if not any(database.parent.iterdir()):
            database.parent.rmdir()
        raise


def run_fit_backfill(root: Path, limit: int = 5) -> int:
    """`--maintenance fit-backfill`：配额感知地补齐 COROS 运动流（CLI 入口）。

    为什么放在这里：FIT 下载是**运维动作**（厂商每日 50 个文件的配额、需要逐条续跑），
    不适合塞进界面按钮。入口复用现有 `coros_stream_ingest.ingest_streams` 与产品审批流，
    不新建服务；检查点写在 `sync_jobs.checkpoint`（phase=fit_streams），中断可续跑。
    """
    import json
    import os

    database = profile_database(root)
    if not database.is_file():
        print(json.dumps({"error": "数据库不存在", "path": str(database)}, ensure_ascii=False))
        return 2
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{database.as_posix()}")
    os.environ["APP_ENV"] = "prod"

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.credential_key import ensure_root_key_for_desktop
    from app.models import DataSource
    # 必须先导入 source_adapter（内部会先加载 app.adapters），
    # 否则先导入 mcp_owner_approval 会撞上 adapters ↔ owner_approval 的循环导入。
    from app.services.source_adapter import build_adapter
    from app.services import coros_oauth
    from app.services import mcp_owner_approval as approval
    from app.services.coros_stream_ingest import ingest_streams, open_fit_job

    ensure_root_key_for_desktop(root)
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    db = sessionmaker(bind=engine)()
    try:
        source = db.get(DataSource, 2)
        if source is None or source.source_type != "coros_mcp":
            print(json.dumps({"error": "COROS 数据源不存在"}, ensure_ascii=False))
            return 2
        adapter = build_adapter(source)
        service = coros_oauth.get_coros_oauth_service()
        flow = approval.OwnerFlow(1, source.id, "coros", "activity_samples")
        flow.auto_decide = lambda binding: True
        flow.audit = lambda event, payload=None: None
        token_ctx = approval.active_flow.set(flow)
        job = open_fit_job(db, 1)
        db.commit()
        try:
            def fetch(label: str, sport: int) -> bytes:
                access = service.get_access_token(1, source.id)
                data, _meta = adapter.client_call_activity_fit_file(access, label, sport)
                return data

            result = ingest_streams(db, 1, limit=limit, fetch=fetch, job=job)
            checkpoint = job.checkpoint or {}
        finally:
            approval.active_flow.reset(token_ctx)
        payload = result.as_dict()
        payload["checkpoint"] = {
            "quota_paused_until": checkpoint.get("quota_paused_until"),
            "quota_message": checkpoint.get("quota_message"),
            "attempted_total": checkpoint.get("attempted_total"),
            "written_total": checkpoint.get("written_total"),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not result.stopped_by_quota else 3
    finally:
        db.close()


def select_profile(operation: str, root: Path, icon: Path | None = None) -> Path | None:
    import tkinter as tk
    from tkinter import filedialog, messagebox

    dialog = tk.Tk()
    dialog.withdraw()
    try:
        if icon is not None:
            dialog.iconbitmap(default=str(icon))
        if operation == "backup":
            output = filedialog.askdirectory(parent=dialog, title="选择保存备份的文件夹")
            if output:
                result = backup_profile(root, Path(output))
                messagebox.showinfo("备份完成", f"请一并保留数据库和校验清单。\n{result.file_path}\n{result.manifest_path}", parent=dialog)
            return None
        if operation == "restore":
            source = filedialog.askopenfilename(parent=dialog, title="选择备份数据库",
                                                 filetypes=[(f"{BRAND_ZH}备份", "*.db")])
            if not source:
                return None
            destination = filedialog.askdirectory(parent=dialog, title="选择用于恢复的空文件夹", mustexist=False)
            if destination:
                restore_profile(Path(source), Path(destination), root)
                messagebox.showinfo("恢复完成", f"恢复副本已保存。请关闭正在运行的{BRAND_ZH}，再从开始菜单打开数据副本。",
                                    parent=dialog)
            return None
        source = filedialog.askdirectory(parent=dialog, title="选择恢复副本所在的文件夹")
        if source:
            selected = Path(source)
            if not profile_database(selected).is_file():
                raise BackupError("PROFILE_MISSING", f"这个文件夹没有{BRAND_ZH}数据。")
            return selected
        return None
    except (BackupError, OSError) as exc:
        messagebox.showerror(BRAND_NAME, str(exc), parent=dialog)
        return None
    finally:
        dialog.destroy()
