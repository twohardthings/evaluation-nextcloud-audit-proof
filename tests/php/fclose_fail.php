<?php
// Does a failed commit at fclose() reach a Node-API caller? Run as www-data.
require '/var/www/html/lib/base.php';
$run = $argv[1];
\OC_Util::setupFS('alice');
$uf = \OCP\Server::get(\OCP\Files\IRootFolder::class)->getUserFolder('alice');
$f = $uf->newFile("Archive/fclose-$run.txt", "original");
chmod('/var/www/archive/main/blobs', 0500);
$out = [];
try {
	$h = $f->fopen('w');
	$out['fwrite'] = fwrite($h, 'new bytes that will not be committed');
	$out['fclose_returned'] = fclose($h);
} catch (\Throwable $e) {
	$out['exception'] = $e->getMessage();
}
try {
	$f->putContent('putContent while blob store is read-only');
	$out['putContent'] = 'returned without exception';
} catch (\Throwable $e) {
	$out['putContent'] = get_class($e) . ': ' . $e->getMessage();
}
chmod('/var/www/archive/main/blobs', 0770);
$out['content_now'] = $f->getContent();
$out['cache_size_now'] = $uf->get("Archive/fclose-$run.txt")->getSize();
echo json_encode($out, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES), "\n";
