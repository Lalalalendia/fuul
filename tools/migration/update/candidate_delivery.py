"""Delivery of the exact offline-verified CI archive, not a production release.

The caller runs the actual native verifier and functional probes against the
copied archive before calling finish_delivery. No new signature, repacking,
installer authority, publisher trust, or publication is created here.
"""
import json
from pathlib import Path
import shutil
import stat

from prepare_release import MAX_MANIFEST, MAX_PACKAGE, digest, ordinary, version
from review_release import bounded_file


def copy_delivery(release, public_key, output, release_version, platform):
    version(release_version)
    if platform not in ("windows-x64", "linux-x64"):
        raise ValueError("unsupported delivery platform")
    output = output.resolve()
    if output.is_relative_to(release) or release.is_relative_to(output):
        raise ValueError("delivery must be separate from the signed input")
    filename = f"FUUL-{release_version}-{platform}.zip"
    files = {
        filename: (release / filename, MAX_PACKAGE, None),
        filename + ".sig": (release / (filename + ".sig"), 64, 64),
        "latest.json": (release / "latest.json", MAX_MANIFEST, None),
        "latest.json.sig": (release / "latest.json.sig", 64, 64),
        "fixture-publisher.raw": (public_key, 32, 32),
    }
    output.mkdir(parents=False, exist_ok=False)
    for name, (source, maximum, exact) in files.items():
        bounded_file(source, maximum, exact)
        with source.open("rb") as reader, (output / name).open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        bounded_file(output / name, maximum, exact)
        if digest(output / name) != digest(source):
            raise ValueError("copied delivery differs: " + name)
    return output


def instructions(manifest, platform, filename, stable_updater=False):
    text = (
        "FUUL — проверяемый кандидат Release / НЕ стабильный релиз\n"
        f"Версия сборки: {manifest['version']}\n"
        f"Git commit (точный checkout CI): {manifest['source_commit']}\n"
        f"Платформа: {platform}\n"
        f"Архив приложения: {filename}\n\n"
        "Подписи созданы временным ключом CI (fixture-publisher.raw), а не ключом владельца.\n"
        + ("Канал обновлений встроен с ключом владельца; подпись этого архива только тестовая.\n"
           if stable_updater else "Автоматическое обновление отключено.\n")
        + "Не публикуйте этот пакет как stable до независимой подписи владельца.\n"
        "SHA256SUMS позволяет проверить целостность скачанных файлов.\n\n"
        "1. Распакуйте ВЕСЬ внутренний ZIP в отдельную новую папку.\n"
        "2. Закройте старую программу Python и её фоновые процессы.\n"
        "   Не запускайте обе версии одновременно. Не удаляйте SQLite WAL/SHM/journal вручную.\n"
        "3. Запустите приложение, подтвердите существующий каталог данных.\n"
        "   Книги и базы остаются в текущей папке. Изменения сохраняются в ней.\n"
        "   Копия всей библиотеки не создаётся. Сохраните имеющийся независимый бэкап.\n\n"
    )
    if platform == "windows-x64":
        text += (
            "Windows x64: запустите fuul.exe. Qt DLL и плагины включены.\n"
            "Требуется официальный Microsoft Visual C++ v14 Redistributable x64\n"
            "(установите, если отсутствует): https://aka.ms/vc14/vc_redist.x64.exe\n"
            "Не скачивайте отдельные DLL с неофициальных сайтов.\n"
        )
    else:
        text += (
            "Ubuntu 24.04 x64: используйте unzip, сохраняющий права файлов.\n"
            "Требуемые системные пакеты Qt (SDK не нужен):\n"
            "sudo apt install libqt6widgets6t64 libqt6test6t64 qt6-qpa-plugins fonts-dejavu-core\n"
            "Запуск из распакованного каталога: ./fuul\n"
            "Другие версии Linux пока не приняты.\n"
        )
    text += (
        "\nPython, Rust и C++ компиляторы не являются пользовательскими зависимостями.\n"
        "Для сетевого сбора/публикаций нужны отдельно настроенный браузер и,\n"
        "где требуется, доверенный совместимый ChromeDriver. Chromium не включён.\n"
        "CI проверял сбор и публикации на изолированных данных/эмуляторах.\n"
        "Не используйте тестовые режимы для реального профиля.\n"
    )
    return text


def finish_delivery(output, manifest, platform, verified, stable_updater=False):
    artifact = manifest["artifacts"][platform]
    filename = artifact["filename"]
    if (verified["production_authority"] is not False
            or verified["version"] != manifest["version"]
            or verified["archive"] != filename
            or verified["sha256"] != artifact["sha256"]
            or verified["files"] != len(artifact["files"])
            or digest(output / filename) != artifact["sha256"]):
        raise ValueError("verified delivery identity differs")
    expected = {filename, filename + ".sig", "latest.json", "latest.json.sig",
                "fixture-publisher.raw"}
    if {path.name for path in output.iterdir()} != expected:
        raise ValueError("unexpected delivery inventory")
    for name in expected:
        if not stat.S_ISREG(ordinary(output / name).st_mode):
            raise ValueError("nonordinary delivery file")
    receipt = {"version": manifest["version"], "commit": manifest["source_commit"],
               "platform": platform, "archive": filename, "archive_sha256": artifact["sha256"],
               "files": verified["files"], "runtime_probe": "PASS",
               "stable_updater": stable_updater,
               "production_authority": False, "signature": "CI fixture only"}
    (output / "README.txt").write_text(instructions(manifest, platform, filename, stable_updater), encoding="utf-8")
    (output / "delivery.json").write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    checks = sorted(expected | {"README.txt", "delivery.json"})
    (output / "SHA256SUMS").write_bytes(
        "".join(f"{digest(output / name)}  {name}\n" for name in checks).encode("ascii"))
    print("PASS exact verified Release delivery; no repack and no production authority", flush=True)
