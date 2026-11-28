"""Build and read back one team's reviewed skill, without archiving the project."""

import argparse
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as ZlibError


BASE_FILES = ("SKILL.md", "README.md", "example.md")
RESERVED = {"tv-workshop", "tv-skill-builder", "con", "prn", "aux", "nul"}
RESOURCE = r"assets/[a-z0-9][a-z0-9_-]*\.(md|txt|csv)"
REVIEW_LIMIT = 4 * 1024 * 1024


def plain_path(path):
    # Reject directory links too. On Windows resolve also follows junctions.
    if path.resolve() != path:
        raise ValueError(f"Нужен обычный путь без ссылок: {path.name}")


def check_skill_header(text, skill_id, for_catalog=False):
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("В SKILL.md нужны имя и описание между строками ---.")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if sep and key in ("name", "description"):
            if key in fields:
                raise ValueError(f"Повтор поля {key} в SKILL.md.")
            fields[key] = value.strip().strip("\"'")
    if fields.get("name") != skill_id or not fields.get("description"):
        raise ValueError("Проверьте имя папки и описание в заголовке SKILL.md.")
    if not any(line.strip() for line in lines[end + 1:]):
        raise ValueError("После заголовка SKILL.md нужна инструкция.")
    if for_catalog:
        header = "\n".join(lines[1:end])
        title = re.search(r"(?m)^metadata:[ \t]*\n[ \t]+title:[ \t]*(.*)$", header)
        if not title or not re.search("[А-Яа-яЁё]", title[1]):
            raise ValueError("Укажите русское название в metadata.title внутри SKILL.md.")


def check_skill_id(skill_id):
    if (len(skill_id) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill_id)
            or skill_id in RESERVED or re.fullmatch(r"(?:com|lpt)[0-9]", skill_id)):
        raise ValueError("Выберите свободное имя скилла из строчных латинских букв, цифр и дефисов.")


def text_file(content, filename):
    text = content.decode("utf-8-sig")
    if not text.strip() or b"\0" in content:
        raise ValueError(f"Ожидается непустой текст UTF-8: {filename}")
    return text


def build(project, skill_id, resources, for_catalog=False):
    check_skill_id(skill_id)
    files = list(BASE_FILES)
    for resource in resources:
        if not re.fullmatch(RESOURCE, resource) or resource in files:
            raise ValueError("Ресурс должен быть отдельным текстовым файлом в assets/ с простым именем.")
        files.append(resource)

    skill = project / ".opencode" / "skills" / skill_id
    entries = {}
    for filename in files:
        path = skill / filename
        plain_path(path)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Проверьте исходный файл: {filename}")
        content = path.read_bytes()
        text = text_file(content, filename)
        if filename == "SKILL.md":
            check_skill_header(text, skill_id, for_catalog)
        entries[f"{skill_id}/{filename}"] = content

    target = project / "Готовые скиллы" / skill_id / f"{skill_id}.zip"
    plain_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".zip", delete=False) as handle:
        temp = Path(handle.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED) as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
        with ZipFile(temp) as archive:
            if archive.namelist() != list(entries) or any(archive.read(n) != b for n, b in entries.items()):
                raise ValueError("Содержимое ZIP отличается от исходных файлов.")
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()
    return target, list(entries)


def reviewed_entries(archive_path):
    with ZipFile(archive_path) as archive:
        files = archive.infolist()
        if not files or sum(item.file_size for item in files) > REVIEW_LIMIT:
            raise ValueError("Ожидается непустой архив до 4 МБ после распаковки.")
        skill_id = files[0].filename.split("/")[0]
        check_skill_id(skill_id)
        entries = {}
        for item in files:
            folder, _, name = item.filename.partition("/")
            file_type = stat.S_IFMT(item.external_attr >> 16)
            if (folder != skill_id or item.orig_filename != item.filename or item.is_dir()
                    or file_type not in (0, stat.S_IFREG)
                    or (name not in BASE_FILES and not re.fullmatch(RESOURCE, name))
                    or item.filename in entries):
                raise ValueError("В архиве нужна одна папка скилла с разрешёнными текстовыми файлами.")
            content = archive.read(item)
            text = text_file(content, name)
            if name == "SKILL.md":
                check_skill_header(text, skill_id)
            entries[item.filename] = content
        if any(f"{skill_id}/{name}" not in entries for name in BASE_FILES):
            raise ValueError("В архиве нужны SKILL.md, README.md и example.md.")
        return entries


def write_entries(root, entries):
    for name, content in entries.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def export_to_desktop(archive, desktop):
    desktop = desktop.resolve(strict=True)
    if not desktop.is_dir():
        raise ValueError("Не найден рабочий стол.")
    entries = reviewed_entries(archive)
    output = desktop / "Готовые скиллы"
    plain_path(output)
    output.mkdir(exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix=f"{archive.stem}-", dir=output))
    copy = destination / archive.name
    try:
        write_entries(destination, entries)
        shutil.copyfile(archive, copy)
        if reviewed_entries(copy) != entries:
            raise ValueError("Содержимое копии ZIP отличается от проверенного архива.")
    except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError):
        shutil.rmtree(destination)
        raise
    return copy


def prepare_review(archive):
    if archive.suffix.lower() != ".zip" or archive.is_symlink() or not archive.is_file():
        raise ValueError("Выберите скачанный ZIP.")
    entries = reviewed_entries(archive)
    temp_root = Path(tempfile.gettempdir()).resolve()
    author = Path.cwd().resolve()
    if temp_root == author or author in temp_root.parents:
        raise ValueError("Временная папка должна находиться вне проекта воркшопа.")
    project = Path(tempfile.mkdtemp(prefix="tv-skill-review-", dir=temp_root))
    try:
        write_entries(project / ".opencode/skills", entries)
    except OSError:
        shutil.rmtree(project)
        raise
    return project


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skill_id", nargs="?")
    parser.add_argument("resources", nargs="*")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--desktop-dir", type=Path)
    options.add_argument("--prepare-review", type=Path)
    args = parser.parse_args()
    if args.prepare_review is not None:
        if args.skill_id:
            parser.error("Для проверки передайте только --prepare-review и путь к ZIP.")
        try:
            print(prepare_review(args.prepare_review))
        except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
            parser.exit(1, f"Архив для проверки отклонён. {exc}\n")
        parser.exit()
    if not args.skill_id:
        parser.error("Укажите имя командного скилла.")
    try:
        output, names = build(Path.cwd().resolve(), args.skill_id, args.resources, bool(args.desktop_dir))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Архив не собран. {exc}\n")
    if args.desktop_dir is not None:
        try:
            output = export_to_desktop(output, args.desktop_dir.absolute())
        except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
            parser.exit(1, f"Рабочий стол недоступен. Готовый ZIP: {output}\n{exc}\n")
    print(str(output), *names, sep="\n")
