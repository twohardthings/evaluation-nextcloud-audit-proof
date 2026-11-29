<?php
declare(strict_types=1);
namespace OCA\EvidenceArchive\Storage;

use Icewind\Streams\CallbackWrapper;
use Icewind\Streams\IteratorDirectory;
use OC\Files\Storage\Common;
use OCP\Files\FileInfo;
use OCP\Files\GenericFileException;
use OCP\Files\Storage\IReliableEtagStorage;
use OCP\Files\Storage\IStorage;
use OCP\IRequest;
use OCP\Server;

/**
 * Feasibility probe: a *logical* archive storage.
 *
 * - Authoritative state lives in an SQLite DB (nodes + append-only hash-chained log).
 * - File contents are immutable blobs with random names, outside the Nextcloud data dir.
 * - Every overridden storage method is traced (request id, method, path) to a trace table.
 * - Writes are staged; a single commit() publishes a blob and appends a log record in one
 *   DB transaction. Part files (Candidate A) are staged without a log record and committed
 *   on the publishing rename. With partfile=false (Candidate B) writeStream() checks the
 *   announced size before committing.
 * - Test-only fail points kill the PHP worker (SIGKILL) at defined steps.
 *
 * Deliberately NOT production code: no ACLs, no Merkle tree, no timestamping.
 */
class ArchiveStorage extends Common implements IReliableEtagStorage {
	// IReliableEtagStorage (public OCP marker): without it, Nextcloud's scanner reuses the cached ETag
	// whenever storage_mtime (1 s resolution) is unchanged, so two writes in the same second keep one ETag.
	private string $archive;
	private bool $partfile;
	private string $root;
	private ?\PDO $pdo = null;

	public function __construct(array $parameters) {
		parent::__construct($parameters);
		$this->archive = (string)($parameters['archive'] ?? 'main');
		$this->partfile = (bool)($parameters['partfile'] ?? false);
		$this->root = '/var/www/archive/' . $this->archive;
	}

	// ------------------------------------------------------------------ infra
	private function db(): \PDO {
		if ($this->pdo) {
			return $this->pdo;
		}
		foreach (['', '/blobs', '/staging'] as $d) {
			if (!is_dir($this->root . $d)) {
				@mkdir($this->root . $d, 0770, true);
			}
		}
		$pdo = new \PDO('sqlite:' . $this->root . '/state.db');
		$pdo->setAttribute(\PDO::ATTR_ERRMODE, \PDO::ERRMODE_EXCEPTION);
		$pdo->setAttribute(\PDO::ATTR_TIMEOUT, 30);
		$pdo->exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=30000;');
		$pdo->exec('CREATE TABLE IF NOT EXISTS nodes (path TEXT PRIMARY KEY, type TEXT NOT NULL, doc TEXT, blob TEXT, digest TEXT, size INTEGER, mtime INTEGER, etag TEXT, partial INTEGER DEFAULT 0)');
		$pdo->exec('CREATE TABLE IF NOT EXISTS log (seq INTEGER PRIMARY KEY, action TEXT, doc TEXT, path TEXT, content TEXT, size INTEGER, prev TEXT, head TEXT, ts INTEGER, req TEXT)');
		$pdo->exec('CREATE TABLE IF NOT EXISTS trace (id INTEGER PRIMARY KEY, ts REAL, pid INTEGER, req TEXT, method TEXT, path TEXT, extra TEXT)');
		$pdo->exec("INSERT OR IGNORE INTO nodes (path,type,mtime,etag) VALUES ('', 'dir', " . time() . ", 'root')");
		return $this->pdo = $pdo;
	}

	private function req(): string {
		try {
			return Server::get(IRequest::class)->getId();
		} catch (\Throwable) {
			return 'cli';
		}
	}

	private function t(string $method, string $path = '', array $extra = []): void {
		try {
			$this->db()->prepare('INSERT INTO trace (ts,pid,req,method,path,extra) VALUES (?,?,?,?,?,?)')
				->execute([microtime(true), getmypid(), $this->req(), $method, $path, json_encode($extra)]);
		} catch (\Throwable) {
		}
	}

	/** Test-only fail point: file /var/www/archive/failpoint contains "<archive>:<point>". Consumed once. */
	/** Test seam: lets tests/php/storage_edges.php interleave another caller between a check and its write lock. */
	public static ?\Closure $testHook = null;

	private function hook(string $point): void {
		if (self::$testHook !== null) {
			(self::$testHook)($point);
		}
	}

	private function failpoint(string $point): void {
		$f = '/var/www/archive/failpoint';
		if (is_file($f) && trim((string)@file_get_contents($f)) === $this->archive . ':' . $point) {
			@unlink($f);
			$this->t('FAILPOINT', '', ['point' => $point]);
			posix_kill(getmypid(), SIGKILL);
		}
	}

	private static function norm(string $path): string {
		return trim(str_replace('//', '/', $path), '/');
	}

	private function node(string $path): ?array {
		$st = $this->db()->prepare('SELECT * FROM nodes WHERE path=?');
		$st->execute([self::norm($path)]);
		$r = $st->fetch(\PDO::FETCH_ASSOC);
		return $r ?: null;
	}

	/**
	 * Only Nextcloud's own DAV staging files (Candidate A mounts) are handled as uncommitted part files.
	 * Any other name ending in ".part" is an ordinary document and must be logged like every other write.
	 */
	private function isPart(string $path): bool {
		return $this->partfile && preg_match('/\.ocTransferId\d+\.part$/', $path) === 1;
	}

	public static function canon(array $rec): string {
		ksort($rec);
		return json_encode($rec, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
	}

	/** Append a log record; caller must hold the write transaction. Returns record head. */
	private function append(string $action, ?string $doc, string $path, ?string $digest, ?int $size): string {
		$pdo = $this->db();
		$last = $pdo->query('SELECT seq, head FROM log ORDER BY seq DESC LIMIT 1')->fetch(\PDO::FETCH_ASSOC);
		$seq = $last ? ((int)$last['seq'] + 1) : 1;
		$prev = $last ? $last['head'] : str_repeat('0', 64);
		$rec = ['v' => 1, 'archive' => $this->archive, 'seq' => $seq, 'action' => $action, 'doc' => $doc,
			'path' => $path, 'content' => $digest, 'size' => $size, 'prev' => $prev];
		$head = hash('sha256', self::canon($rec));
		$pdo->prepare('INSERT INTO log (seq,action,doc,path,content,size,prev,head,ts,req) VALUES (?,?,?,?,?,?,?,?,?,?)')
			->execute([$seq, $action, $doc, $path, $digest, $size, $prev, $head, time(), $this->req()]);
		return $head;
	}

	/** Drop cached temp copies (LocalTempFileTrait) of $path and everything below it, whatever key spelling was used. */
	private function forgetCached(string $path): void {
		$p = self::norm($path);
		foreach (array_keys($this->cachedFiles) as $key) {
			$k = self::norm((string)$key);
			if ($p === '' || $k === $p || str_starts_with($k, $p . '/')) {
				unset($this->cachedFiles[$key]);
			}
		}
	}

	private function parentExists(string $path): bool {
		$p = dirname(self::norm($path));
		$p = ($p === '.') ? '' : $p;
		$n = $this->node($p);
		return $n !== null && $n['type'] === 'dir';
	}

	/**
	 * Single commit service. $staging is a complete file in staging/.
	 * Returns committed byte count; throws on any failure (fail closed).
	 */
	private function commit(string $path, string $staging, ?int $expected, bool $partial): int {
		$path = self::norm($path);
		$this->failpoint('staged');
		clearstatcache(true, $staging);
		$size = filesize($staging);
		if ($expected !== null && $size !== $expected) {
			@unlink($staging);
			$this->t('commit_rejected_size', $path, ['expected' => $expected, 'got' => $size]);
			throw new GenericFileException("Size mismatch for $path: expected $expected, got $size");
		}
		$digest = hash_file('sha256', $staging);
		$blob = bin2hex(random_bytes(16));
		if (!@rename($staging, $this->root . '/blobs/' . $blob)) {
			@unlink($staging);
			$this->t('commit_failed', $path, ['step' => 'blob']);
			throw new CommitFailedException('blob publication failed');
		}
		@chmod($this->root . '/blobs/' . $blob, 0440);
		$this->failpoint('blob');
		$pdo = $this->db();
		$pdo->exec('BEGIN IMMEDIATE');
		try {
			$old = $this->node($path);
			if ($old && $old['type'] === 'dir') {
				throw new CommitFailedException("$path is a directory");
			}
			// the parent may have been removed or renamed while the content was staged
			$parent = dirname($path);
			if ($parent !== '.' && $parent !== '') {
				$pn = $this->node($parent);
				if (!$pn || $pn['type'] !== 'dir') {
					throw new CommitFailedException("parent of $path no longer exists");
				}
			}
			$doc = ($old && !$old['partial']) ? $old['doc'] : bin2hex(random_bytes(8));
			$etag = null;
			if (!$partial) {
				$head = $this->append($old && !$old['partial'] ? 'write' : 'create', $doc, $path, $digest, $size);
				$etag = substr($head, 0, 20);
			} else {
				$etag = 'part' . substr($digest, 0, 16);
			}
			$pdo->prepare('INSERT OR REPLACE INTO nodes (path,type,doc,blob,digest,size,mtime,etag,partial) VALUES (?,?,?,?,?,?,?,?,?)')
				->execute([$path, 'file', $doc, $blob, $digest, $size, time(), $etag, $partial ? 1 : 0]);
			$this->failpoint('before_commit');
			$pdo->exec('COMMIT');
		} catch (\Throwable $e) {
			$pdo->exec('ROLLBACK');
			@unlink($this->root . '/blobs/' . $blob);  // unreferenced: the transaction did not commit
			$this->t('commit_failed', $path, ['step' => 'db', 'error' => $e->getMessage()]);
			throw $e;
		}
		$this->forgetCached($path);
		$this->t('commit', $path, ['digest' => $digest, 'size' => $size, 'partial' => $partial]);
		$this->failpoint('after_commit');
		return $size;
	}

	// ------------------------------------------------------------- identity
	public function getId(): string {
		return 'evidencearchive::' . $this->archive;
	}

	public function needsPartFile(): bool {
		$this->t('needsPartFile', '', ['ret' => $this->partfile]);
		return $this->partfile;
	}

	public function free_space(string $path): int|float|false {
		return FileInfo::SPACE_UNKNOWN;
	}

	public function getETag(string $path): string|false {
		$n = $this->node($path);
		if (!$n) {
			return false;
		}
		if ($n['type'] !== 'dir') {
			return $n['etag'];
		}
		// Stable directory ETag (IReliableEtagStorage): a digest over the subtree's paths and etags. It changes
		// exactly when a descendant is created, written, renamed or removed. The substr() predicate is not indexable,
		// so each call scans the nodes table: fine for a probe, a stored per-directory ETag is needed at scale.
		$p = self::norm($path);
		$st = $this->db()->prepare("SELECT path, etag FROM nodes WHERE path=? OR (? = '' AND path<>'') OR substr(path,1,?)=? ORDER BY path");
		$st->execute([$p, $p, mb_strlen($p) + 1, $p . '/']);
		$h = hash_init('sha256');
		foreach ($st->fetchAll(\PDO::FETCH_NUM) as [$cp, $ce]) {
			hash_update($h, $cp . "\0" . $ce . "\n");
		}
		return substr(hash_final($h), 0, 20);
	}

	public function getLocalFile(string $path): string|false {
		$r = parent::getLocalFile($path); // Common: copies to a temp file via fopen('r')
		$this->t('getLocalFile', $path, ['ret' => $r]);
		return $r;
	}

	// -------------------------------------------------------------- reading
	public function stat(string $path): array|false {
		$n = $this->node($path);
		if (!$n) {
			return false;
		}
		return ['size' => $n['type'] === 'dir' ? 0 : (int)$n['size'], 'mtime' => (int)$n['mtime']];
	}

	public function filetype(string $path): string|false {
		$n = $this->node($path);
		return $n ? $n['type'] : false;
	}

	public function file_exists(string $path): bool {
		return $this->node($path) !== null;
	}

	public function opendir(string $path) {
		$p = self::norm($path);
		$prefix = $p === '' ? '' : $p . '/';
		$st = $this->db()->prepare("SELECT path FROM nodes WHERE path<>'' AND substr(path,1,?)=?");
		$st->execute([mb_strlen($prefix), $prefix]);
		$names = [];
		foreach ($st->fetchAll(\PDO::FETCH_COLUMN) as $child) {
			$rest = $p === '' ? $child : substr($child, strlen($p) + 1);
			if ($rest !== '' && !str_contains($rest, '/')) {
				$names[] = $rest;
			}
		}
		return IteratorDirectory::wrap($names);
	}

	public function hasUpdated(string $path, int $time): bool {
		return $this->filemtime($path) > $time;
	}

	public function fopen(string $path, string $mode) {
		$this->t('fopen', $path, ['mode' => $mode]);
		$path = self::norm($path);
		$m = str_replace(['b', 't'], '', $mode);
		if ($m === 'r') {
			$n = $this->node($path);
			if (!$n || $n['type'] !== 'file') {
				return false;
			}
			if ($n['blob'] === null) {
				return fopen('php://memory', 'r');
			}
			return fopen($this->root . '/blobs/' . $n['blob'], 'rb');
		}
		if ($m === 'w') {
			if (!$this->parentExists($path)) {
				return false;
			}
			$this->db();
			$staging = $this->root . '/staging/' . bin2hex(random_bytes(16));
			$fh = fopen($staging, 'wb');
			$partial = $this->isPart($path);
			// fclose() of a writable stream cannot report a failed commit back to the caller.
			return CallbackWrapper::wrap($fh, null, null, function () use ($path, $staging, $partial): void {
				try {
					$this->commit($path, $staging, null, $partial);
				} catch (\Throwable $e) {
					$this->t('commit_failed_on_close', $path, ['e' => $e->getMessage()]);
				}
			}, null, function ($s): void {
				fflush($s);
				fsync($s);
			});
		}
		// a, r+, w+, x, c ... : explicitly unsupported (partial overwrite/append semantics)
		$this->t('fopen_rejected', $path, ['mode' => $mode]);
		return false;
	}

	public function writeStream(string $path, $stream, ?int $size = null): int {
		$this->t('writeStream', $path, ['size' => $size]);
		if (!$this->parentExists($path)) {
			throw new CommitFailedException('parent missing');
		}
		$this->db();
		$staging = $this->root . '/staging/' . bin2hex(random_bytes(16));
		$fh = fopen($staging, 'wb');
		$count = stream_copy_to_stream($stream, $fh);
		fflush($fh);
		fsync($fh);
		fclose($fh);
		if (is_resource($stream)) {
			fclose($stream);
		}
		if ($count === false) {
			@unlink($staging);
			throw new CommitFailedException('copy failed');
		}
		return $this->commit($path, $staging, $size, $this->isPart($path));
	}

	public function file_put_contents(string $path, mixed $data): int|float|false {
		$this->t('file_put_contents', $path);
		// Not via Common::file_put_contents(): that goes through fopen('w') + fclose(), and PHP ignores a
		// stream's close result, so a failed commit would be reported as success (Node API putContent).
		// Returning false here makes File::putContent() throw, without any change to Nextcloud.
		if (!is_string($data) && !is_resource($data)) {
			return false;
		}
		// always hand writeStream() a private copy: it closes its input, and a caller's resource must stay open
		$stream = fopen('php://temp', 'w+b');
		$size = is_string($data) ? fwrite($stream, $data) : stream_copy_to_stream($data, $stream);
		// a short write (temp space or file-size limit) must not become the "expected" size of the commit
		// For a resource, feof() alone is not enough: stream_copy_to_stream() on a plain file can copy everything
		// without setting EOF, so probe for one more byte (none left = complete).
		$complete = is_string($data) ? $size === strlen($data)
			: ($size !== false && (feof($data) || (fread($data, 1) === '' && feof($data))));
		if (!$complete) {
			$this->t('file_put_contents_failed', $path, ['e' => 'incomplete staging copy']);
			fclose($stream);
			return false;
		}
		rewind($stream);
		try {
			return $this->writeStream($path, $stream, $size);
		} catch (\Throwable $e) {
			$this->t('file_put_contents_failed', $path, ['e' => $e->getMessage()]);
			return false;
		}
	}

	// ------------------------------------------------------------- mutation
	public function mkdir(string $path): bool {
		$this->t('mkdir', $path);
		$path = self::norm($path);
		$pdo = $this->db();
		$pdo->exec('BEGIN IMMEDIATE'); // check and insert under one write lock
		if ($this->node($path) || !$this->parentExists($path)) {
			$pdo->exec('ROLLBACK');
			return false;
		}
		$pdo->prepare('INSERT INTO nodes (path,type,mtime,etag) VALUES (?,?,?,?)')
			->execute([$path, 'dir', time(), uniqid()]);
		$pdo->exec('COMMIT');
		return true;
	}

	public function rmdir(string $path): bool {
		$this->t('rmdir', $path);
		$path = self::norm($path);
		$n = $this->node($path);
		if (!$n || $n['type'] !== 'dir' || $path === '') {
			return false;
		}
		$pdo = $this->db();
		$pdo->exec('BEGIN IMMEDIATE');
		$n = $this->node($path); // re-read under the write lock
		if (!$n || $n['type'] !== 'dir') {
			$pdo->exec('ROLLBACK');
			return false;
		}
		// literal prefix match (no LIKE: '_' and '%' in names must not act as wildcards)
		$st = $pdo->prepare("SELECT * FROM nodes WHERE substr(path,1,?)=? AND type='file' AND partial=0");
		$st->execute([mb_strlen($path) + 1, $path . '/']);
		foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $f) {
			$this->append('retract', $f['doc'], $f['path'], null, null);
		}
		$pdo->prepare('DELETE FROM nodes WHERE path=? OR substr(path,1,?)=?')->execute([$path, mb_strlen($path) + 1, $path . '/']);
		$pdo->exec('COMMIT');
		$this->forgetCached($path);
		return true;
	}

	public function unlink(string $path): bool {
		$this->t('unlink', $path);
		$path = self::norm($path);
		$n = $this->node($path);
		if (!$n) {
			return false;
		}
		if ($n['type'] === 'dir') {
			return $this->rmdir($path);
		}
		$pdo = $this->db();
		$pdo->exec('BEGIN IMMEDIATE');
		$n = $this->node($path); // re-read under the write lock: it may have been removed or replaced meanwhile
		if (!$n || $n['type'] !== 'file') {
			$pdo->exec('ROLLBACK');
			return $n !== null && $this->rmdir($path);
		}
		if (!$n['partial']) {
			$this->append('retract', $n['doc'], $path, null, null); // blob is kept
		}
		$pdo->prepare('DELETE FROM nodes WHERE path=?')->execute([$path]);
		$pdo->exec('COMMIT');
		$this->forgetCached($path);
		return true;
	}

	public function touch(string $path, ?int $mtime = null): bool {
		$this->t('touch', $path, ['mtime' => $mtime]);
		$n = $this->node($path);
		if (!$n) {
			if (!$this->parentExists($path)) {
				return false; // never create a file node without a parent directory
			}
			$staging = $this->root . '/staging/' . bin2hex(random_bytes(16));
			$this->db();
			touch($staging);
			$this->commit($path, $staging, 0, $this->isPart($path));
		}
		$this->db()->prepare('UPDATE nodes SET mtime=? WHERE path=?')->execute([$mtime ?? time(), self::norm($path)]);
		return true;
	}

	public function rename(string $source, string $target): bool {
		$this->t('rename', $source, ['target' => $target]);
		$source = self::norm($source);
		$target = self::norm($target);
		if ($source === $target) {
			return $this->file_exists($source); // no-op: must not retract the document it would "replace"
		}
		$src = $this->node($source);
		if (!$src || $source === '' || $target === '' || !$this->parentExists($target)
			|| str_starts_with($target . '/', $source . '/') || str_starts_with($source . '/', $target . '/')) {
			return false; // missing source, root, or source and target overlap (descendant or ancestor)
		}
		$pdo = $this->db();
		$this->hook('rename_before_lock');
		$pdo->exec('BEGIN IMMEDIATE');
		try {
			// re-validate under the write lock: another caller may have removed or moved the source,
			// or removed the target's parent, since the checks above
			$src = $this->node($source);
			if (!$src || !$this->parentExists($target)) {
				$pdo->exec('ROLLBACK');
				return false;
			}
			$dst = $this->node($target);
			if ($dst && $dst['type'] !== $src['type']) {
				$pdo->exec('ROLLBACK');
				return false; // file onto directory or directory onto file
			}
			if ($src['type'] === 'file' && $src['partial'] && !$this->isPart($target)) {
				// Candidate A: the publishing rename of a fully written part file IS the commit point.
				$doc = ($dst && !$dst['partial']) ? $dst['doc'] : bin2hex(random_bytes(8));
				$head = $this->append($dst ? 'write' : 'create', $doc, $target, $src['digest'], (int)$src['size']);
				$pdo->prepare('DELETE FROM nodes WHERE path=?')->execute([$source]);
				$pdo->prepare('INSERT OR REPLACE INTO nodes (path,type,doc,blob,digest,size,mtime,etag,partial) VALUES (?,?,?,?,?,?,?,?,0)')
					->execute([$target, 'file', $doc, $src['blob'], $src['digest'], $src['size'], time(), substr($head, 0, 20)]);
				$this->failpoint('before_commit');
				$pdo->exec('COMMIT');
				$this->forgetCached($source);
				$this->forgetCached($target);
				$this->t('commit', $target, ['via' => 'publish-rename', 'digest' => $src['digest']]);
				$this->failpoint('after_commit');
				return true;
			}
			if ($dst) {
				// every committed document under the replaced destination is retracted before its rows go
				$st = $pdo->prepare("SELECT * FROM nodes WHERE (path=? OR substr(path,1,?)=?) AND type='file' AND partial=0 ORDER BY path");
				$st->execute([$target, mb_strlen($target) + 1, $target . '/']);
				foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $f) {
					$this->append('retract', $f['doc'], $f['path'], null, null);
				}
				$pdo->prepare('DELETE FROM nodes WHERE path=? OR substr(path,1,?)=?')->execute([$target, mb_strlen($target) + 1, $target . '/']);
			}
			$st = $pdo->prepare('SELECT * FROM nodes WHERE path=? OR substr(path,1,?)=? ORDER BY path');
			$st->execute([$source, mb_strlen($source) + 1, $source . '/']);
			foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $row) {
				$new = $target . substr($row['path'], strlen($source));
				if ($row['type'] === 'file' && !$row['partial']) {
					$head = $this->append('rename', $row['doc'], $new, $row['digest'], (int)$row['size']);
					$row['etag'] = substr($head, 0, 20);
				}
				$pdo->prepare('UPDATE nodes SET path=?, etag=? WHERE path=?')->execute([$new, $row['etag'], $row['path']]);
			}
			$pdo->exec('COMMIT');
			$this->forgetCached($source);
			$this->forgetCached($target);
			return true;
		} catch (\Throwable $e) {
			$pdo->exec('ROLLBACK');
			throw $e;
		}
	}

	public function copy(string $source, string $target): bool {
		$this->t('copy', $source, ['target' => $target]);
		$src = $this->node($source);
		if (!$src) {
			return false;
		}
		$t = self::norm($target);
		$sn = self::norm($source);
		if ($t === $sn) {
			return true; // self-copy: Common::copy() would delete the target (= the source) first
		}
		if ($src['type'] === 'dir') {
			if ($t === '' || $sn === '' || str_starts_with($t . '/', $sn . '/') || str_starts_with($sn . '/', $t . '/')) {
				return false; // overlapping directory copy would recurse into or delete its own source
			}
			return parent::copy($source, $target);
		}
		if ($src['partial'] || !$this->parentExists($t)) {
			return false;
		}
		// Content-addressed reuse of the immutable blob, new document identity.
		$pdo = $this->db();
		$this->hook('copy_before_lock');
		$pdo->exec('BEGIN IMMEDIATE');
		$src = $this->node($sn); // re-validate source and target parent under the write lock
		if (!$src || $src['type'] !== 'file' || $src['partial'] || !$this->parentExists($t)) {
			$pdo->exec('ROLLBACK');
			return false;
		}
		$dst = $this->node($t);
		if ($dst && $dst['type'] === 'dir') {
			$pdo->exec('ROLLBACK');
			return false; // never turn a directory row into a file row (its descendants would be orphaned)
		}
		$doc = ($dst && !$dst['partial']) ? $dst['doc'] : bin2hex(random_bytes(8));
		$head = $this->append($dst ? 'write' : 'copy', $doc, $t, $src['digest'], (int)$src['size']);
		$pdo->prepare('INSERT OR REPLACE INTO nodes (path,type,doc,blob,digest,size,mtime,etag,partial) VALUES (?,?,?,?,?,?,?,?,0)')
			->execute([$t, 'file', $doc, $src['blob'], $src['digest'], $src['size'], time(), substr($head, 0, 20)]);
		$pdo->exec('COMMIT');
		$this->forgetCached($t);
		return true;
	}

	public function copyFromStorage(IStorage $sourceStorage, string $sourceInternalPath, string $targetInternalPath, bool $preserveMtime = false): bool {
		$this->t('copyFromStorage', $targetInternalPath, ['from' => $sourceStorage->getId() . ':' . $sourceInternalPath]);
		if ($sourceStorage === $this || $sourceStorage->is_dir($sourceInternalPath)) {
			return parent::copyFromStorage($sourceStorage, $sourceInternalPath, $targetInternalPath, $preserveMtime);
		}
		// Common::copyFromStorage() unlinks the target when the copy fails. Here a failed commit leaves the
		// old version untouched, so unlinking would record a retraction of a document that never changed.
		$source = $sourceStorage->fopen($sourceInternalPath, 'r');
		if (!$source) {
			return false;
		}
		try {
			$this->writeStream($targetInternalPath, $source);
		} catch (\OCP\Files\NotPermittedException $e) {
			throw new \OCP\Files\ForbiddenException($e->getMessage(), false, $e);
		} catch (\Exception $e) {
			$this->t('copyFromStorage_failed', $targetInternalPath, ['e' => $e->getMessage()]);
			return false;
		}
		if ($preserveMtime) {
			$mtime = $sourceStorage->filemtime($sourceInternalPath);
			$this->touch($targetInternalPath, is_int($mtime) ? $mtime : null);
		}
		return true;
	}

	public function moveFromStorage(IStorage $sourceStorage, string $sourceInternalPath, string $targetInternalPath): bool {
		$this->t('moveFromStorage', $targetInternalPath, ['from' => $sourceStorage->getId() . ':' . $sourceInternalPath]);
		return parent::moveFromStorage($sourceStorage, $sourceInternalPath, $targetInternalPath);
	}

	public function isUpdatable(string $path): bool {
		$p = self::norm($path);
		return $this->file_exists($p === '.' ? '' : $p);
	}

	public function isDeletable(string $path): bool {
		$p = self::norm($path);
		return $p !== '' && $this->file_exists($p);
	}
}
