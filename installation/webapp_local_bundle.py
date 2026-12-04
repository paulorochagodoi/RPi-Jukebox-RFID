#!/usr/bin/env python3
"""Build and install a commit-addressed local Web App bundle."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile


SHA = re.compile(r'^[0-9a-f]{40}$')
SHA256 = re.compile(r'^[0-9a-f]{64}$')


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(chunk)
    return checksum.hexdigest()


def git_head(source):
    return subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--verify', 'HEAD'], text=True).strip()


def clean_checkout(source):
    repository_root = subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--show-toplevel'],
                                              text=True).strip()
    if Path(repository_root).resolve() != source:
        raise ValueError('Source must be the root of the Git checkout')
    status = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=normal'],
                                     text=True)
    if status:
        raise ValueError('Source checkout must be clean, including untracked files')


def create(source, output):
    source = source.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(source):
        raise ValueError('Output must be outside the source checkout')
    clean_checkout(source)
    commit = git_head(source)
    if not SHA.fullmatch(commit):
        raise ValueError('Source commit must be a full SHA-1')
    node_version = subprocess.check_output(['node', '--version'], text=True).strip()
    if not re.fullmatch(r'v22\.(?:1[2-9]|[2-9][0-9])\.\d+(?:[-+].*)?', node_version):
        raise ValueError(f'Node 22.12 or later in the 22.x series is required, found {node_version}')
    webapp = source / 'src/webapp'
    subprocess.run(['npm', 'ci'], cwd=webapp, check=True)
    subprocess.run(['npm', 'run', 'build'], cwd=webapp, check=True)
    clean_checkout(source)
    if git_head(source) != commit:
        raise ValueError('Source HEAD changed during build')
    build = webapp / 'build'
    if not (build / 'index.html').is_file():
        raise ValueError('Build has no index.html')
    files = {}
    for path in sorted(build.rglob('*')):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f'Unsupported build entry: {path}')
        if path.is_file():
            files[path.relative_to(build).as_posix()] = digest(path)
    manifest = json.dumps({'format': 1, 'commit': commit, 'files': files}, sort_keys=True).encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or Path(str(output) + '.sha256').exists():
        raise ValueError('Output bundle or checksum already exists')
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        temp_path = Path(temp)
        manifest_path = temp_path / 'manifest.json'
        manifest_path.write_bytes(manifest)
        archive_path = temp_path / 'bundle.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as archive:
            archive.add(manifest_path, arcname='manifest.json', recursive=False)
            for name in files:
                archive.add(build / name, arcname='build/' + name, recursive=False)
        checksum_path = temp_path / 'checksum'
        checksum_path.write_text(digest(archive_path) + '\n', encoding='ascii')
        clean_checkout(source)
        if git_head(source) != commit:
            raise ValueError('Source HEAD changed while packaging')
        os.replace(archive_path, output)
        os.replace(checksum_path, str(output) + '.sha256')
    print(f'Created {output} for commit {commit}')


def validate_members(archive, expected_commit):
    members = archive.getmembers()
    names = [member.name for member in members]
    if len(names) != len(set(names)) or names.count('manifest.json') != 1:
        raise ValueError('Bundle has duplicate entries or no manifest')
    for member in members:
        parts = PurePosixPath(member.name).parts
        if (not member.isfile() or member.name.startswith('/') or '..' in parts
                or (member.name != 'manifest.json' and (len(parts) < 2 or parts[0] != 'build'))
                or '/'.join(parts) != member.name):
            raise ValueError(f'Unsupported bundle entry: {member.name}')
    manifest_member = archive.getmember('manifest.json')
    if manifest_member.size > 1024 * 1024:
        raise ValueError('Manifest is too large')
    manifest = json.load(archive.extractfile(manifest_member))
    if not isinstance(manifest, dict) or set(manifest) != {'format', 'commit', 'files'}:
        raise ValueError('Invalid bundle manifest')
    files = manifest['files']
    if type(manifest['format']) is not int or manifest['format'] != 1 or manifest['commit'] != expected_commit:
        raise ValueError('Bundle format or source commit does not match installed HEAD')
    if not isinstance(files, dict) or 'index.html' not in files:
        raise ValueError('Bundle manifest lacks Web App files')
    if set(names) != {'manifest.json'} | {'build/' + name for name in files}:
        raise ValueError('Bundle files do not match manifest')
    return files


def install(bundle, destination, expected_commit):
    if not SHA.fullmatch(expected_commit):
        raise ValueError('Installed HEAD must be a full SHA-1')
    checksum_path = Path(str(bundle) + '.sha256')
    expected_digest = checksum_path.read_text(encoding='ascii').strip()
    if not SHA256.fullmatch(expected_digest) or digest(bundle) != expected_digest:
        raise ValueError('Bundle SHA-256 checksum is invalid or does not match')
    destination = destination.parent.resolve() / destination.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise ValueError(f'Build destination already exists: {destination}')
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / 'build'
        stage.mkdir()
        with tarfile.open(bundle, 'r:gz') as archive:
            files = validate_members(archive, expected_commit)
            for name, checksum in files.items():
                if not isinstance(checksum, str) or not SHA256.fullmatch(checksum):
                    raise ValueError(f'Invalid checksum for {name}')
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                content = archive.extractfile('build/' + name)
                file_hash = hashlib.sha256()
                with target.open('xb') as output:
                    for chunk in iter(lambda: content.read(1024 * 1024), b''):
                        output.write(chunk)
                        file_hash.update(chunk)
                if file_hash.hexdigest() != checksum:
                    raise ValueError(f'Checksum mismatch for {name}')
        os.rename(stage, destination)
    print(f'Installed local Web App bundle for commit {expected_commit}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    producer = commands.add_parser('create')
    producer.add_argument('--source', type=Path, required=True)
    producer.add_argument('--output', type=Path, required=True)
    consumer = commands.add_parser('install')
    consumer.add_argument('--bundle', type=Path, required=True)
    consumer.add_argument('--destination', type=Path, required=True)
    consumer.add_argument('--commit', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'create':
            create(args.source, args.output)
        else:
            install(args.bundle, args.destination, args.commit)
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f'Local Web App bundle error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
