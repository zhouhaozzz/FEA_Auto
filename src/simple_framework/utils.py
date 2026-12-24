import os
import glob
import shutil

def ensure_dirs(paths):
    """Ensure output directories exist."""
    for path in paths:
        if not os.path.exists(path):
            os.makedirs(path)

def clear_dir(path):
    """Delete all files in a directory."""
    if os.path.exists(path):
        for file_name in os.listdir(path):
            file_path = os.path.join(path, file_name)
            try:
                if os.path.isfile(file_path):
                    os.unlink(file_path)
                elif os.path.isdir(file_path):
                    shutil.rmtree(file_path)
            except Exception as e:
                print(f"Failed to delete {file_path}. Reason: {e}")

def get_files_by_ext(folder, ext):
    """Get files with specific extension."""
    return glob.glob(os.path.join(folder, f"*.{ext}"))
