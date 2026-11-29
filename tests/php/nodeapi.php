<?php
// Run inside the app container as www-data: php nodeapi.php <run>
require '/var/www/html/lib/base.php';
$run = $argv[1];
\OC_Util::setupFS('alice');
$uf = \OCP\Server::get(\OCP\Files\IRootFolder::class)->getUserFolder('alice');
$out = [];
$f = $uf->newFile("Archive/node-$run.txt", "ABCDEF");
$out['newFile_size'] = $f->getSize();
$f->putContent("XYZXYZ");
$out['putContent_read'] = $f->getContent();
foreach (['a', 'r+', 'w+', 'c', 'x'] as $mode) {
	try {
		$h = $f->fopen($mode);
		$out["fopen_$mode"] = $h === false ? 'false' : 'resource';
		if (is_resource($h)) { fwrite($h, 'ZZ'); fclose($h); }
	} catch (\Throwable $e) {
		$out["fopen_$mode"] = get_class($e) . ': ' . $e->getMessage();
	}
}
$out['content_after_modes'] = $f->getContent();
$h = $f->fopen('w');
fwrite($h, 'written via fopen w');
$out['fclose_w'] = fclose($h);
$out['content_after_w'] = $f->getContent();
// getLocalFile through the View
$view = new \OC\Files\View('/alice/files');
$lf = $view->getLocalFile("Archive/node-$run.txt");
$out['getLocalFile'] = $lf;
$out['getLocalFile_under_archive_root'] = str_starts_with((string)$lf, '/var/www/archive');
// getLocalFile() must not hand out a stale temp copy after the file changed
$view->file_put_contents("Archive/node-$run.txt", 'second content');
$lf2 = $view->getLocalFile("Archive/node-$run.txt");
$out['getLocalFile_after_overwrite_is_fresh'] = file_get_contents($lf2) === 'second content';
echo json_encode($out, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES), "\n";
