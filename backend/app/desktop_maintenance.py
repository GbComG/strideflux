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
