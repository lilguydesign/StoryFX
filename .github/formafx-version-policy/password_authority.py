"""Refuse a FormaFX application that manages its own password.

Rule of Jerry Kamgang, 26 Dec 2026: one person has one password, held by one
authority (GoTrue behind https://api.formafx.com/auth/v1), for every current and
future application. An application may show a password field, but it must send
the value to that authority and store nothing.

Two uses, standard library only:
- release: formafx_version.py calls check_release() on the application tree;
- pull request: --base SHA --head SHA reads only the added lines, so the job
  needs neither the whole tree nor any key.
Output: rule, file and line number. The matching text is never printed."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

AUTHORITY_HOST = 'api.formafx.com'
AUTHORITY = f'https://{AUTHORITY_HOST}/auth/v1'
MAX_FILE_BYTES = 1_500_000

RULES = {
    'other_supabase_project': re.compile(
        r'https?://[a-z0-9]{20}\.supabase\.(?:co|in)\b', re.I),
    'other_auth_server': re.compile(
        rf'https?://(?!{re.escape(AUTHORITY_HOST)}/|127\.0\.0\.1|localhost)'
        r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?::\d+)?/auth/v1/(?:token|signup)', re.I),
    'other_identity_provider': re.compile(
        r'identitytoolkit\.googleapis\.com|\b(?:signIn|createUser)WithEmailAndPassword\b'
        r'|\.auth0\.com|\bcognito-idp\.|\bCognitoUserPool\b|\bclerk\.accounts\b'
        r'|[\'"](?:next-auth|better-auth|passport-local|lucia-auth)[\'"]', re.I),
    'own_password_hash': re.compile(
        r'\bpassword_(?:hash|verify)\s*\(|\b(?:generate|check)_password_hash\b'
        r'|\bPASSWORD_(?:BCRYPT|ARGON2ID?)\b|\b(?:bcrypt|argon2|scrypt)(?:js|Sync)?\s*(?:\(|\.(?!dll\b))'
        r'|[\'"](?:bcrypt|bcryptjs|argon2|scrypt-js)[\'"]|\bPasswordHasher\b'
        r'|\bCryptContext\s*\(|\bgen_salt\s*\(', re.I),
    'own_password_column': re.compile(
        r'^\s*(?:add\s+column\s+(?:if\s+not\s+exists\s+)?)?["`]?'
        r'(?:user_|member_|account_|login_)?(?:password|passwd|mot_de_passe)'
        r'(?:_hash|_digest|_salt|_encrypted)?["`]?\s+'
        r'(?:text|varchar|character\s+varying|bytea|char|blob)\b', re.I),
}
SQL_ONLY = frozenset({'own_password_column'})
GREP = (r'supabase\.(co|in)|/auth/v1/(token|signup)|identitytoolkit|WithEmailAndPassword'
        r'|auth0\.com|cognito|clerk\.accounts|next-auth|better-auth|passport-local|lucia-auth'
        r'|password_|passwd|mot_de_passe|bcrypt|argon2|scrypt|PasswordHasher|CryptContext'
        r'|gen_salt|password["`]?[[:space:]]+(text|varchar|character|bytea|char|blob)')

# Not shipped as application code: tests, notes, generated or vendored files.
IGNORED = re.compile(
    r'(?:^|/)(?:tests?|integration_test|__tests__|fixtures|docs?|reports|node_modules|vendor'
    r'|third_party|build|dist|bin|obj|\.dart_tool|\.local|packages/[^/]*_patched)(?:/|$)'
    r'|(?:^|/)(?:test_[^/]*|[^/]*[._-]test\.[a-z]+|[^/]*Tests?\.[a-z]+)$'
    r'|\.(?:md|txt|lock|map|svg|png|jpg|webp|pdf|woff2?|snap)$|\.min\.m?js$'
    r'|(?:^|/)(?:package-lock\.json|main\.dart\.js)$', re.I)

# (application, path prefix, rule): reviewed cases, each with its reason.
EXCEPTIONS = {
    ('linkfx', 'includes/', 'own_password_hash'):
        'YOURLS engine; its native administration is closed (LegacyGuard + nginx, HTTP 503)',
    ('relancefx', 'tools/local_suspension/legacy_credentials.py', 'own_password_hash'):
        'protection of Excel sheets, no user account',
    ('*', 'tools/release/versioning/password_authority.py', '*'): 'the rules themselves',
    ('*', '.github/formafx-version-policy/password_authority.py', '*'): 'the rules themselves',
}


class PasswordAuthorityRefused(ValueError):
    """Raised with a code and locations; never with the matching text."""


def _git(root, *args):
    return subprocess.run(['git', '-c', 'safe.directory=*', '-c', 'core.commitGraph=false',
                           '-C', str(root), *args], capture_output=True)


def excepted(app, path, rule):
    return any(owner in ('*', app) and path.startswith(prefix) and name in ('*', rule)
               for owner, prefix, name in EXCEPTIONS)


def match_line(app, path, text):
    """Names of the rules broken by one line of one shipped file."""
    if IGNORED.search(path):
        return []
    found = []
    for rule, pattern in RULES.items():
        if rule in SQL_ONLY and not path.lower().endswith('.sql'):
            continue
        if pattern.search(text) and not excepted(app, path, rule):
            found.append(rule)
    return found


def scan_ref(root, app, ref):
    """Tracked files of one reviewed commit, below root."""
    result = _git(root, 'grep', '-n', '-I', '-i', '-E', '--full-name', GREP, ref, '--', '.')
    if result.returncode not in (0, 1):
        raise PasswordAuthorityRefused('password_authority_scan_failed')
    findings = []
    for line in result.stdout.decode(errors='replace').splitlines():
        parts = line[len(ref) + 1:].split(':', 2)
        if len(parts) == 3:
            findings += [(rule, parts[0], int(parts[1]))
                         for rule in match_line(app, parts[0], parts[2])]
    return findings


def scan_folder(root, app):
    """Export or folder outside Git."""
    findings = []
    for path in sorted(Path(root).rglob('*')):
        name = path.relative_to(root).as_posix()
        if IGNORED.search(name) or '/.git/' in '/' + name or not path.is_file():
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        raw = path.read_bytes()
        if b'\0' in raw[:4096]:
            continue
        for number, text in enumerate(raw.decode(errors='replace').splitlines(), 1):
            findings += [(rule, name, number) for rule in match_line(app, name, text)]
    return findings


def scan_added_lines(root, app, base, head):
    result = _git(root, 'diff', '--unified=0', '--no-color', '--no-ext-diff',
                  '--diff-filter=ACMR', base, head, '--')
    if result.returncode:
        raise PasswordAuthorityRefused('password_authority_scan_failed')
    findings, path, number = [], None, 0
    for line in result.stdout.decode(errors='replace').splitlines():
        if line.startswith('+++ '):
            path = line[6:].strip('"') if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            number = int(re.search(r'\+(\d+)', line)[1])
        elif line.startswith('+') and path:
            findings += [(rule, path, number) for rule in match_line(app, path, line[1:])]
            number += 1
    return findings


def scan_application(root, app):
    """Reviewed main branch when the folder is a repository, else the folder."""
    if _git(root, 'rev-parse', '--git-dir').returncode == 0:
        for ref in ('origin/main', 'HEAD'):
            if _git(root, 'rev-parse', '--verify', '--quiet', ref + '^{commit}').returncode == 0:
                return scan_ref(root, app, ref)
    return scan_folder(root, app)


def declared_applications(registry):
    names = set()
    for app, entry in registry['apps'].items():
        names |= {app, *entry.get('aliases', [])}
    return names


def refuse(findings):
    if findings:
        places = ', '.join(f'{rule}@{path}:{number}' for rule, path, number in findings[:8])
        raise PasswordAuthorityRefused(
            f'own_password_refused: use {AUTHORITY} ({len(findings)}): {places}')


def check_release(app, root, registry_path=None):
    """Called before a version is computed: declared application, no own password."""
    # Present next to the canonical planner; absent from the copies in other repositories.
    registry_path = registry_path or (
        Path(__file__).resolve().parents[3] / 'ops/auth/password_paths/registry.json')
    if registry_path.is_file():
        registry = json.loads(registry_path.read_text(encoding='utf-8'))
        if app not in declared_applications(registry):
            raise PasswordAuthorityRefused(
                f'password_path_not_declared:{app} (ops/auth/password_paths/registry.json)')
    refuse(scan_application(Path(root).resolve(), app))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', default='*')
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--base')
    parser.add_argument('--head')
    args = parser.parse_args(argv)
    try:
        if args.base or args.head:
            if not all(re.fullmatch(r'[a-f0-9]{40}', ref or '') for ref in (args.base, args.head)):
                raise PasswordAuthorityRefused('exact_commit_refs_required')
            refuse(scan_added_lines(args.root, args.app, args.base, args.head))
        else:
            refuse(scan_application(args.root.resolve(), args.app))
    except PasswordAuthorityRefused as refused:
        print(json.dumps({'error': str(refused)}), file=sys.stderr)
        return 2
    print(json.dumps({'status': 'single_password_authority', 'authority': AUTHORITY}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
