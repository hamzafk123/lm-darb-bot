<?php
// RedBall Store: روابط التحميل كيبانو بسمية السيت (redball.si/dl/...) والملف كيجي من البوت.
$t = isset($_GET['t']) ? $_GET['t'] : '';
header('Cache-Control: no-store');
header('X-LiteSpeed-Cache-Control: no-cache');
header('X-Robots-Tag: noindex');
if (!preg_match('/^[A-Za-z0-9_-]{10,64}$/', $t)) {
    http_response_code(404);
    header('Content-Type: text/html; charset=utf-8');
    exit('<!doctype html><meta charset="utf-8"><p style="font-family:sans-serif;text-align:center;margin-top:60px">الرابط غير صحيح.</p>');
}
$headers = array();
$ch = curl_init('https://lm-darb-bot.onrender.com/dl/' . $t);
curl_setopt_array($ch, array(
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_CONNECTTIMEOUT => 60,
    CURLOPT_TIMEOUT => 150,
    CURLOPT_HEADERFUNCTION => function ($c, $line) use (&$headers) {
        $p = explode(':', $line, 2);
        if (count($p) == 2) { $headers[strtolower(trim($p[0]))] = trim($p[1]); }
        return strlen($line);
    },
));
if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    curl_setopt($ch, CURLOPT_POST, true);
    curl_setopt($ch, CURLOPT_POSTFIELDS, '');
}
$body = curl_exec($ch);
$code = (int) curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
curl_close($ch);
if ($body === false || $code === 0) {
    http_response_code(502);
    header('Content-Type: text/html; charset=utf-8');
    exit('<!doctype html><meta charset="utf-8"><p style="font-family:sans-serif;text-align:center;margin-top:60px">تعذّر الوصول إلى الملف الآن. أعد المحاولة بعد دقيقة.</p>');
}
http_response_code($code);
foreach (array('Content-Type', 'Content-Disposition') as $h) {
    if (isset($headers[strtolower($h)])) { header($h . ': ' . $headers[strtolower($h)]); }
}
header('Content-Length: ' . strlen($body));
echo $body;
