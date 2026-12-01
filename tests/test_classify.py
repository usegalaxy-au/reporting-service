import re

import pytest

from analysis import classify, filters

HOST_PLACEHOLDER = '<HOST>'


@pytest.mark.parametrize('target', [
    '/wp-login.php',
    '/x/shell.php?cmd=id',
    '/wp-content/plugins/a/b.php',
    '/.git/config',
    '/foo/.env',
    '/api/smtp/smtp%2ejson',
    '/cgi-bin/',
    '/login.action',
    '/backup.zip',
    '/containers/json',
    '/id_rsa',
    '/ssl/localhost.key',
    '/terraform.tfstate',
    '/serviceAccountKey.json',
    '/secrets.yml',
    '/docker-compose.yaml',
    '/key.json',
    '/gcp-key.json',
    '/sa.json',
    '/config.env',
    '/appsettings.Development.json',
    '/_environment',
    '/phpinfo',
    '/phpinfo.php.save',
    '/index.php~',
    '/icons/%252e%252e/%252e%252e/etc',
    '/datasets/abc/display/?p=1%27%20UNION%20SELECT%20NULL',
    '/pma',
    '/pma2/',
    '/phpMyAdmin-5.1/',
    '/solr?x=1',
    '/ecp/Current/x.js',
    '/Jenkinsfile',
    '/config/jenkinsFile?v=1',
    '/remote/login',
    '/remote/logincheck',
    '/wordpress/',
    '/wp-admin',
    '/.gitlab-ci.yml',
    '/.github/workflows/deploy.yml',
    '/.envrc',
])
def test_scanner_targets_match(target):
    assert classify.scanner_match(target)


@pytest.mark.parametrize('target', [
    '/',
    '/history/current_history_json?since=2026-08-01T04:06:22',
    '/api/histories?limit=10',
    '/datasets/abc/display/plugins/RegexSequenceSearch/css/main.css',
    '/.well-known/passkey-endpoints',
    '/static/dist/libs.bundled.js?v=1',
    '/ipython',
    '/apple-touch-icon.png',
    '/admin/users',
    '/visa.json',
    '/login/token.php',
    '/login/token.php?service=moodle_mobile_app',
    '/pmartin',
    '/jenkinson/x',
    '/wordpressfan',
])
def test_genuine_targets_do_not_match(target):
    assert classify.scanner_match(target) is None


@pytest.mark.parametrize('target,expected', [
    ('/api/histories', 'legit_api'),
    ('/api/unprivileged_tools', 'legit_api'),
    ('/api/trs_search?query=x', 'legit_api'),
    ('/api/tools/fetch', 'legit_api'),
    ('/api/php/config', 'bogus_api'),
    ('/api/.env', 'bogus_api'),
    ('/api/x/y.php', 'bogus_api'),
    ('/api/api/workflows/abc', 'bogus_api'),
    ('/history/current_history_json', 'none'),
    ('/', 'none'),
])
def test_api_kind(target, expected):
    path = target.partition('?')[0]
    assert classify.api_kind(path, target) == expected


def test_legit_api_with_scanner_payload_is_not_legit():
    target = '/api/histories?q=<script>alert(1)</script>'
    assert classify.api_kind('/api/histories', target) == 'bogus_api'


def test_tool_and_crawler_patterns():
    assert re.search(classify.TOOL_UA_PATTERNS, 'Mozilla/5.0 zgrab/0.x')
    assert re.search(classify.TOOL_UA_PATTERNS, 'ivre-masscan/1.3')
    assert re.search(classify.CRAWLER_UA_PATTERN, 'Mozilla/5.0 Bytespider')
    assert re.search(classify.MONITOR_UA_PATTERN,
                     'CloudWatchSynthetics/arn:aws:synthetics')


def _log_line(target: str, status: int = 404, ua: str = '-') -> str:
    return (f'198.51.100.7 - - [03/Aug/2026:23:00:03 +0000] '
            f'"GET {target} HTTP/1.1" {status} 169 "-" "{ua}"')


def _scan_counts(line):
    """Whether galaxy-scan counts this line towards a ban."""
    return (_matches(filters.scan_failregex(), line)
            and not _matches(filters.scan_ignoreregex(), line))


def _matches(regexes, line):
    return any(
        re.search(r.replace(HOST_PLACEHOLDER, r'(\S+)'), line)
        for r in regexes)


@pytest.mark.parametrize('target', [
    '/x.php', '/a/wp-login.php?x=1', '/.env', '/api/smtp/smtp%2ejson',
    '/backup.zip', '/containers/json',
])
def test_generated_scan_regex_matches_scanner_lines(target):
    assert _matches(filters.scan_failregex(), _log_line(target))


@pytest.mark.parametrize('line', [
    _log_line('/api/histories', 200),
    _log_line('/.well-known/passkey-endpoints'),
    _log_line('/ipython'),
    _log_line('/ip'),
    _log_line('/static/a.js', 200, 'Mozilla/5.0 x.php'),
    '198.51.100.7 - - [03/Aug/2026:23:00:03 +0000] "GET /static/a.js '
    'HTTP/1.1" 200 0 "http://x/a.php" "-"',
])
def test_generated_scan_regex_ignores_genuine_lines(line):
    assert not _matches(filters.scan_failregex(), line)


@pytest.mark.parametrize('target', [
    '/graphql', '/v1/graphql', '/dist/.vite/manifest.json', '/dashboard',
    '/admin/login', '/config.json?x=1', '/panel', '/info', '/auth',
    '/chat/config.json',
])
def test_app_probes_match_only_on_4xx(target):
    assert classify.scanner_match(target, 404) == 'app_probe'
    assert classify.scanner_match(target, 200) is None
    assert classify.scanner_match(target) is None
    assert _matches(filters.scan_failregex(), _log_line(target, 404))
    assert not _matches(filters.scan_failregex(), _log_line(target, 200))


@pytest.mark.parametrize('target', [
    '/user/login', '/api/histories', '/datasets/abc/display/x.css',
    '/dashboards', '/static/config.json', '/apple-touch-icon.png',
    '/authnz/oidc/callback',
])
def test_app_probe_ignores_other_4xx(target):
    assert classify.scanner_match(target, 404) is None
    assert not _matches(filters.scan_failregex(), _log_line(target, 404))


def test_malformed_regex_matches_tls_probe():
    line = ('198.51.100.7 - - [03/Aug/2026:23:00:09 +0000] '
            '"\\x16\\x03\\x01\\x00\\xBA" 400 150 "-" "-"')
    assert _matches([filters.MALFORMED_REQUEST], line)
    assert not _matches(
        [filters.MALFORMED_REQUEST], _log_line('/', 200))


def test_checked_in_filter_files_are_up_to_date():
    assert filters.stale_files() == []


def test_every_scanner_pattern_has_a_description():
    names = {*classify.SCANNER_PATH_PATTERNS, *classify.SCANNER_4XX_PATTERNS,
             *classify.SCANNER_EXEMPT_PATTERNS}
    assert names == set(classify.SCANNER_DESCRIPTIONS)


def test_scan_filter_comment_lists_patterns_in_regex_order():
    text = filters.render_filter(
        filters.scan_failregex(), [], filters.scan_description())
    comment, _, body = text.partition('[Definition]')
    names = [*classify.SCANNER_PATH_PATTERNS, *classify.SCANNER_4XX_PATTERNS]
    positions = [comment.index(f' {n} ') for n in names]
    assert positions == sorted(positions)
    assert len(names) == body.count('<HOST>')


def test_rendered_filters_load_with_fail2ban_interpolation(tmp_path):
    # fail2ban treats % as interpolation; the URL-encoded patterns must be
    # escaped as %% and decode back to the exact regexes.
    for name, (fail, ignore) in filters.definitions().items():
        path = tmp_path / f'{name}.conf'
        path.write_text(filters.render_filter(fail, ignore))
        assert filters.load_filter(path) == (fail, ignore), name
    assert any('%' in r for r in filters.scan_failregex())


def test_scan_ignoreregex_exempts_moodle_token_only():
    fail, ignore = filters.scan_failregex(), filters.scan_ignoreregex()
    exempt = _log_line('/login/token.php', 404)
    # It looks like a PHP probe, but the ignoreregex lets it through.
    assert _matches(fail, exempt) and _matches(ignore, exempt)
    for target in ('/login/token.php?x=1',):
        assert _matches(ignore, _log_line(target))
    for target in ('/x/login/token.php', '/wp-login.php', '/token.php'):
        assert not _matches(ignore, _log_line(target)), target


@pytest.mark.parametrize('target', [
    '/u/pmartin/w/my-flow',
    '/u/jenkinson/h/x',
    '/u/wordpressfan/p/x',
    # Exact scanner names, which NAME_END can't tell apart.
    '/u/telescope/h/x',
    '/u/bob/w/solr',
    '/u/bob/v/telescope-images/',
])
def test_share_links_are_not_scans(target):
    assert classify.scanner_match(target, 200) is None
    assert not _scan_counts(_log_line(target, 200))


@pytest.mark.parametrize('target', [
    '/u/a/w/b?x=<script',
    '/u/a/w/../../.env',
    '/u/a/w/b/.env',
    '/u/a/.env',
    '/x/u/a/w/solr',
])
def test_share_link_exemption_is_narrow(target):
    assert classify.scanner_match(target)
    assert _scan_counts(_log_line(target))


@pytest.mark.parametrize('text', [
    'a /login/token.php z',
    'GET /login/token.php z',
    '"GET /login/token.php z',
    'GET /u/a/w/b z',
])
def test_scan_exemptions_only_apply_to_the_request(text):
    assert _scan_counts(_log_line('/.env', ua=text))
    referer = _log_line('/.env').replace('"-" "-"', f'"{text}" "-"')
    assert text in referer
    assert _scan_counts(referer)


@pytest.mark.parametrize('ua', [
    'Mozilla/5.0 zgrab/0.x',
    'zgrab2/1.0',
    'ivre-masscan/1.3',
    'Mozilla/5.0 (compatible; Nmap Scripting Engine)',
    'sqlmap/1.7',
    'Fuzz Faster U Fool v2',
    'Nuclei - Open-source project (github.com/projectdiscovery/nuclei)',
])
def test_attack_tool_agents_match(ua):
    assert re.search(classify.TOOL_UA_PATTERNS, ua)
    assert _matches(filters.badagent_failregex(), _log_line('/', 200, ua))


@pytest.mark.parametrize('ua', [
    'GenMapper/1.2',
    'nmapper/1.0',
    'nucleic-acid-client/1.0',
    'nuclei-segmentation/1.0',
    'python-httpx/0.28.1',
    'httpx - Open-source project (github.com/projectdiscovery/httpx)',
])
def test_genuine_agents_do_not_match(ua):
    assert not re.search(classify.TOOL_UA_PATTERNS, ua)
    assert not _matches(filters.badagent_failregex(), _log_line('/', 200, ua))
