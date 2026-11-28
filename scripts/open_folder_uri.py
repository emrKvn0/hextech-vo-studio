# -*- coding: utf-8 -*-
"""
Hextech VO Studio - Windows Özel Protokol (hextech-folder://) Klasör Açıcı
Tarayıcıdan gelen hextech-folder://open?folder=...&file=... bağlantısını çözer
ve Windows Dosya Gezgini'nde (8.3 kısa yol ile Türkçe/virgül sorunsuz) açar.
"""

import ctypes
import os
import subprocess
import sys
import urllib.parse


def to_short_path(path_str: str) -> str:
    if not path_str or sys.platform != 'win32':
        return path_str
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(path_str, buf, len(buf))
    return buf.value if (n and n < len(buf)) else path_str


def main():
    if len(sys.argv) < 2:
        return
    raw_uri = sys.argv[1].strip()
    parsed = urllib.parse.urlparse(raw_uri)
    if parsed.scheme.lower() != 'hextech-folder':
        return

    params = urllib.parse.parse_qs(parsed.query)
    folder_path = params.get('folder', [''])[0].strip()
    file_path = params.get('file', [''])[0].strip()

    abs_file = os.path.abspath(file_path) if file_path else ''
    abs_folder = os.path.abspath(folder_path) if folder_path else (os.path.dirname(abs_file) if abs_file else '')

    if abs_file and os.path.isfile(abs_file):
        short_file = to_short_path(abs_file)
        subprocess.Popen(['explorer.exe', f'/select,{short_file}'])
        return

    if abs_folder and os.path.isdir(abs_folder):
        short_folder = to_short_path(abs_folder)
        subprocess.Popen(['explorer.exe', short_folder])


if __name__ == '__main__':
    main()
