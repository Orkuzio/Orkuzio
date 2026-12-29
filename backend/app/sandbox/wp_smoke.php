<?php
// Prova funzionale di un plugin WordPress, dentro il container usa e getta (vedi wordpress.py).
// Ogni riga stampata è un JSON: {"check", "ok", "detail"} oppure {"log": [...]}.
// Variabili con il prefisso smoke_: WordPress usa (e cancella) nomi come $plugin.

$smoke_mode = $argv[1] ?? '';
$smoke_slug = getenv('PLUGIN_SLUG');
$smoke_main = getenv('PLUGIN_MAIN');
$smoke_plugin = "$smoke_slug/$smoke_main";
$smoke_site = 'http://127.0.0.1:8080';
$_SERVER['HTTP_HOST'] = '127.0.0.1:8080';
$_SERVER['SERVER_NAME'] = '127.0.0.1';
$_SERVER['REQUEST_URI'] = '/';

function out($check, $ok, $detail)
{
    echo json_encode(['check' => $check, 'ok' => $ok, 'detail' => $detail]), "\n";
}

function short($text, $max = 300)
{
    $text = trim(preg_replace('/\s+/', ' ', strip_tags((string) $text)));
    return strlen($text) > $max ? substr($text, 0, $max) . '…' : $text;
}

if ($smoke_mode === 'db') {
    // Il database è pronto? (MariaDB parte in qualche secondo)
    mysqli_report(MYSQLI_REPORT_OFF);
    $db = @mysqli_connect(getenv('WORDPRESS_DB_HOST'), getenv('WORDPRESS_DB_USER'),
        getenv('WORDPRESS_DB_PASSWORD'), getenv('WORDPRESS_DB_NAME'));
    exit($db ? 0 : 1);
}

if ($smoke_mode === 'install') {
    define('WP_INSTALLING', true);
    require '/tmp/wp/wp-load.php';
    require_once ABSPATH . 'wp-admin/includes/upgrade.php';
    ob_start();
    $result = wp_install('Prova', 'admin', 'admin@example.test', false, '', wp_generate_password(20));
    ob_end_clean();
    global $wp_version;
    out('installazione di WordPress ' . $wp_version, !empty($result['user_id']), 'PHP ' . PHP_VERSION);
    exit(empty($result['user_id']) ? 1 : 0);
}

require '/tmp/wp/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';

if ($smoke_mode === 'deps') {
    // Plugin richiesti (es. WooCommerce): attivati prima di quello in prova.
    foreach (array_filter(explode(' ', (string) getenv('DEP_PLUGINS'))) as $smoke_dep) {
        ob_start();
        try {
            $result = activate_plugin($smoke_dep);
        } catch (Throwable $e) {
            $result = new WP_Error('eccezione', get_class($e) . ': ' . $e->getMessage());
        }
        ob_end_clean();
        out("plugin richiesto $smoke_dep", !is_wp_error($result),
            is_wp_error($result) ? short($result->get_error_message()) : 'attivato');
    }
    exit;
}

if ($smoke_mode === 'activate') {
    deactivate_plugins($smoke_plugin, true);
    ob_start();
    try {
        $result = activate_plugin($smoke_plugin);
    } catch (Throwable $e) {
        $result = new WP_Error('eccezione', get_class($e) . ': ' . $e->getMessage()
            . ' (' . basename($e->getFile()) . ':' . $e->getLine() . ')');
    }
    $printed = ob_get_clean();
    if (is_wp_error($result)) {
        out('attivazione del plugin', false, short($result->get_error_message() . ' ' . $printed));
    } else {
        out('attivazione del plugin', true, trim($printed) === '' ? 'ok'
            : 'ok, ma ha stampato: ' . short($printed, 200));
    }
    exit;
}

if ($smoke_mode === 'shortcodes') {
    // Gli shortcode del plugin: eseguiti uno per uno, poi messi in una pagina vera.
    global $shortcode_tags;
    $mine = [];
    foreach ($shortcode_tags as $tag => $callback) {
        try {
            if (is_array($callback)) {
                $file = (new ReflectionMethod($callback[0], $callback[1]))->getFileName();
            } elseif (is_string($callback) && strpos($callback, '::') !== false) {
                $file = (new ReflectionMethod($callback))->getFileName();
            } else {
                $file = (new ReflectionFunction($callback))->getFileName();
            }
        } catch (Throwable $e) {
            continue;
        }
        if (strpos((string) $file, "/plugins/$smoke_slug/") === false) {
            continue;
        }
        $mine[] = $tag;
        ob_start();
        try {
            $html = do_shortcode("[$tag]");
            $printed = ob_get_clean();
            out("shortcode [$tag]", true, strlen($html . $printed) . ' caratteri');
        } catch (Throwable $e) {
            ob_end_clean();
            out("shortcode [$tag]", false, get_class($e) . ': ' . short($e->getMessage())
                . ' (' . basename($e->getFile()) . ':' . $e->getLine() . ')');
        }
    }
    if ($mine) {
        $content = implode("\n\n", array_map(fn($t) => "[$t]", $mine));
        $id = wp_insert_post(['post_type' => 'page', 'post_status' => 'publish',
            'post_title' => 'Prova shortcode', 'post_content' => $content]);
        file_put_contents('/tmp/shortcode_page', (string) $id);
    }
    exit;
}

function fetch($url, $cookies)
{
    $curl = curl_init($url);
    curl_setopt_array($curl, [CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 60,
        CURLOPT_FOLLOWLOCATION => false, CURLOPT_COOKIE => $cookies]);
    $body = (string) curl_exec($curl);
    $code = curl_getinfo($curl, CURLINFO_RESPONSE_CODE);
    $error = curl_error($curl);
    curl_close($curl);
    return [$code, $body, $error];
}

function check_page($label, $url, $cookies)
{
    [$code, $body, $error] = fetch($url, $cookies);
    if ($error) {
        out($label, false, "richiesta non riuscita: $error");
        return '';
    }
    $problem = null;
    if ($code >= 500) {
        $problem = "HTTP $code";
    }
    if (preg_match('/(Fatal error|Parse error|Uncaught [A-Za-z\\\\]+|critical error)[^<]{0,200}/i', $body, $m)) {
        $problem = short(($problem ? "$problem, " : '') . $m[0]);
    }
    out($label, $problem === null, $problem ?? "HTTP $code, " . strlen($body) . ' caratteri');
    return $body;
}

if ($smoke_mode === 'pages') {
    $expire = time() + 3600;
    $cookies = AUTH_COOKIE . '=' . rawurlencode(wp_generate_auth_cookie(1, $expire, 'auth')) . '; '
        . LOGGED_IN_COOKIE . '=' . rawurlencode(wp_generate_auth_cookie(1, $expire, 'logged_in'));
    check_page('pagina iniziale del sito', "$smoke_site/", '');
    // La prima visita alla bacheca può reindirizzare una volta sola (es. la procedura guidata di
    // WooCommerce): una visita a vuoto prima, così le due varianti vedono le stesse pagine.
    fetch("$smoke_site/wp-admin/", $cookies);
    $admin = check_page('bacheca di amministrazione', "$smoke_site/wp-admin/", $cookies);
    if (is_file('/tmp/shortcode_page')) {
        $id = trim(file_get_contents('/tmp/shortcode_page'));
        check_page('pagina con gli shortcode del plugin', "$smoke_site/?page_id=$id", '');
    }
    // Le pagine di amministrazione del plugin, dai link del menu.
    // Prima quelle che compaiono nel codice del plugin (le sue), poi le altre.
    preg_match_all('/admin\.php\?page=([A-Za-z0-9_.\-]+)/', $admin, $m);
    $source = '';
    $dir = WP_PLUGIN_DIR . "/$smoke_slug";
    foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator($dir, FilesystemIterator::SKIP_DOTS)) as $f) {
        if (substr($f->getFilename(), -4) === '.php') {
            $source .= file_get_contents($f->getPathname());
        }
    }
    $pages = array_unique($m[1]);
    usort($pages, fn($a, $b) => (strpos($source, "'$b'") !== false || strpos($source, "\"$b\"") !== false)
        <=> (strpos($source, "'$a'") !== false || strpos($source, "\"$a\"") !== false));
    foreach (array_slice($pages, 0, 10) as $page) {
        check_page("pagina di amministrazione «{$page}»", "$smoke_site/wp-admin/admin.php?page=$page", $cookies);
    }
    exit;
}

if ($smoke_mode === 'log') {
    $lines = is_file('/tmp/wp-debug.log') ? file('/tmp/wp-debug.log', FILE_IGNORE_NEW_LINES) : [];
    echo json_encode(['log' => array_slice($lines, 0, 400)]), "\n";
    exit;
}
