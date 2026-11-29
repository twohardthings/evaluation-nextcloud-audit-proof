<?php
// Run inside the app container as www-data: php storage_edges.php <archive-name>
// Exercises ArchiveStorage directly (no DAV layer) on a throw-away archive.
require '/var/www/html/lib/base.php';
use OCA\EvidenceArchive\Storage\ArchiveStorage;
$s = new ArchiveStorage(['archive' => $argv[1], 'partfile' => false]);
$s->file_exists(''); // creates state.db
$pdo = new \PDO('sqlite:/var/www/archive/' . $argv[1] . '/state.db');
$log = fn() => $pdo->query('SELECT action, path FROM log ORDER BY seq')->fetchAll(\PDO::FETCH_NUM);
$n = fn() => (int)$pdo->query('SELECT count(*) FROM log')->fetchColumn();
$out = [];
$s->mkdir('d');
// 1. ".part" name on a Candidate B mount is an ordinary document
$before = $n();
$s->file_put_contents('d/minutes.part', 'real document');
$out['part_name_logged'] = $n() === $before + 1;
// 2. rename onto itself is a no-op
$s->file_put_contents('d/x.txt', 'x');
$before = $n();
$out['self_rename_ret'] = $s->rename('d/x.txt', 'd/x.txt');
$out['self_rename_no_record'] = $n() === $before;
$out['self_rename_still_readable'] = $s->file_get_contents('d/x.txt') === 'x';
// 3. directory replaced by rename: its documents are retracted first
$s->mkdir('src'); $s->file_put_contents('src/a.txt', 'a');
$s->mkdir('dst'); $s->file_put_contents('dst/old.txt', 'old');
$before = $n();
$out['dir_over_dir_ret'] = $s->rename('src', 'dst');
$out['dir_over_dir_log'] = array_slice($log(), $before);
// 4. file onto directory / directory into own subtree are refused
$s->mkdir('box'); $s->file_put_contents('box/in.txt', 'in');
$out['rename_file_onto_dir'] = $s->rename('d/x.txt', 'box');
$out['rename_into_own_subtree'] = $s->rename('box', 'box/sub');
$s->mkdir('box/inner'); $s->file_put_contents('box/inner/doc.txt', 'doc');
$before = $n();
$out['rename_onto_ancestor'] = $s->rename('box/inner', 'box');
$out['rename_onto_ancestor_no_record'] = $n() === $before && $s->file_get_contents('box/inner/doc.txt') === 'doc';
$before = $n();
$out['touch_missing_parent'] = $s->touch('nope/file.txt');
$out['touch_missing_parent_no_record'] = $n() === $before && !$s->file_exists('nope/file.txt');
// 5. copy onto a directory is refused, the directory and its child survive
$before = $n();
$out['copy_onto_dir_ret'] = $s->copy('d/x.txt', 'box');
$out['copy_onto_dir_no_record'] = $n() === $before;
$out['dir_still_dir'] = $s->filetype('box') === 'dir' && $s->file_get_contents('box/in.txt') === 'in';
// 5b. directory self-copy and overlapping directory copies leave everything in place
$before = $n();
$out['dir_self_copy'] = $s->copy('box', 'box');
$out['dir_copy_into_self'] = $s->copy('box', 'box/inner/again');
$out['dir_copy_onto_ancestor'] = $s->copy('box/inner', 'box');
$out['dir_copies_no_record'] = $n() === $before && $s->file_get_contents('box/in.txt') === 'in' && $s->file_get_contents('box/inner/doc.txt') === 'doc';
// 6. stable directory ETags
$e1 = $s->getETag('box'); $e2 = $s->getETag('box');
$s->file_put_contents('box/in.txt', 'changed');
$e3 = $s->getETag('box'); $r1 = $s->getETag('');
$s->file_put_contents('d/x.txt', 'x2');
$out['dir_etag_stable'] = $e1 === $e2;
$out['dir_etag_changes_on_child_write'] = $e1 !== $e3;
$out['root_etag_changes_on_any_write'] = $r1 !== $s->getETag('');
$out['sibling_etag_unchanged'] = $e3 === $s->getETag('box');
// 7. cached temp copies (getLocalFile) of descendants are dropped on directory rename and removal
$s->mkdir('tc'); $s->file_put_contents('tc/a.txt', 'first');
$l1 = file_get_contents($s->getLocalFile('tc/a.txt'));
$s->rename('tc', 'tc-moved');
$out['localfile_gone_after_dir_rename'] = $s->getLocalFile('tc/a.txt') === false; // before anything is recreated
$s->mkdir('tc'); $s->file_put_contents('tc/a.txt', 'second');
$l2 = file_get_contents($s->getLocalFile('tc/a.txt'));
$s->rmdir('tc');
$out['localfile_gone_after_rmdir'] = $s->getLocalFile('tc/a.txt') === false;
$s->mkdir('tc'); $s->file_put_contents('tc/a.txt', 'third');
$l3 = file_get_contents($s->getLocalFile('tc/a.txt'));
$out['localfile_after_dir_rename_and_rmdir'] = [$l1, $l2, $l3];
// 8. the parent is removed (or renamed) while the content is being staged: the commit must fail
class RunOnRead {
	public static $cb;
	public $context;
	private bool $done = false;
	public function stream_open($p, $m, $o, &$op): bool { return true; }
	public function stream_read(int $n): string|false {
		if ($this->done) { return ''; }
		$this->done = true;
		(self::$cb)();
		return 'late content';
	}
	public function stream_eof(): bool { return $this->done; }
	public function stream_stat(): array { return []; }
}
stream_wrapper_register('runonread', 'RunOnRead');
foreach (['rmdir' => fn() => $s->rmdir('race'), 'rename' => fn() => $s->rename('race', 'race-moved')] as $how => $cb) {
	$s->mkdir('race');
	RunOnRead::$cb = $cb;
	$before = $n();
	$blobsBefore = count(glob('/var/www/archive/' . $argv[1] . '/blobs/*'));
	try {
		$s->writeStream('race/child.txt', fopen('runonread://x', 'r'));
		$r = 'succeeded';
	} catch (\Throwable $e) {
		$r = get_class($e);
	}
	$out["parent_{$how}_during_stage"] = $r;
	$out["parent_{$how}_during_stage_clean"] = !$s->file_exists('race/child.txt') && !$s->file_exists('race-moved/child.txt')
		&& $pdo->query("SELECT count(*) FROM log WHERE path LIKE 'race%/child.txt'")->fetchColumn() == 0
		&& count(glob('/var/www/archive/' . $argv[1] . '/blobs/*')) === $blobsBefore
		&& $pdo->query("SELECT count(*) FROM nodes WHERE path LIKE 'race%/child.txt'")->fetchColumn() == 0;
	if ($s->is_dir('race-moved')) { $s->rmdir('race-moved'); }
}
// 9. another caller changes state between a check and the write lock (rename source removed, copy target parent removed)
$once = function (string $at, callable $fn) { ArchiveStorage::$testHook = function ($p) use ($at, $fn) {
	if ($p === $at) { ArchiveStorage::$testHook = null; $fn(); } }; };
$s->file_put_contents('rsrc.txt', 'source'); $s->file_put_contents('rdst.txt', 'target');
$once('rename_before_lock', fn() => $s->unlink('rsrc.txt'));
$before = $n();
$out['rename_source_vanished_ret'] = $s->rename('rsrc.txt', 'rdst.txt');
$out['rename_source_vanished_target_kept'] = $s->file_get_contents('rdst.txt') === 'target'
	&& $pdo->query("SELECT count(*) FROM log WHERE seq > $before AND path = 'rdst.txt'")->fetchColumn() == 0;
$s->mkdir('cpar'); $s->file_put_contents('csrc.txt', 'copy me');
$once('copy_before_lock', fn() => $s->rmdir('cpar'));
$before = $n();
$out['copy_parent_vanished_ret'] = $s->copy('csrc.txt', 'cpar/child.txt');
$out['copy_parent_vanished_clean'] = !$s->file_exists('cpar/child.txt')
	&& $pdo->query("SELECT count(*) FROM nodes WHERE path = 'cpar/child.txt'")->fetchColumn() == 0
	&& $pdo->query("SELECT count(*) FROM log WHERE seq > $before AND path = 'cpar/child.txt'")->fetchColumn() == 0;
ArchiveStorage::$testHook = null;
echo json_encode($out, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES), "\n";
