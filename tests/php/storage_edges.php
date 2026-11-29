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
// 5. copy onto a directory is refused, the directory and its child survive
$before = $n();
$out['copy_onto_dir_ret'] = $s->copy('d/x.txt', 'box');
$out['copy_onto_dir_no_record'] = $n() === $before;
$out['dir_still_dir'] = $s->filetype('box') === 'dir' && $s->file_get_contents('box/in.txt') === 'in';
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
$s->mkdir('tc'); $s->file_put_contents('tc/a.txt', 'second');
$l2 = file_get_contents($s->getLocalFile('tc/a.txt'));
$s->rmdir('tc');
$s->mkdir('tc'); $s->file_put_contents('tc/a.txt', 'third');
$l3 = file_get_contents($s->getLocalFile('tc/a.txt'));
$out['localfile_after_dir_rename_and_rmdir'] = [$l1, $l2, $l3];
echo json_encode($out, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES), "\n";
