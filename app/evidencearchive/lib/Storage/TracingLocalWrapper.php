<?php
declare(strict_types=1);
namespace OCA\EvidenceArchive\Storage;

use OC\Files\Storage\Wrapper\Wrapper;
use OCP\Files\Storage\IStorage;

/**
 * Anti-pattern under test: an *observing* wrapper around an ordinary Local storage
 * that hashes/logs whatever it sees. Every method call that reaches the wrapper is
 * appended to /var/www/archive/naive-trace.jsonl, so we can see which mutations
 * bypass it entirely.
 */
class TracingLocalWrapper extends Wrapper {
	private function t(string $m, array $a): void {
		@file_put_contents('/var/www/archive/naive-trace.jsonl',
			json_encode(['ts' => microtime(true), 'pid' => getmypid(), 'm' => $m, 'a' => $a], JSON_UNESCAPED_SLASHES) . "\n", FILE_APPEND);
	}

	public function getId(): string {
		return 'evidencearchive::naive';
	}

	public function fopen(string $path, string $mode) {
		$this->t('fopen', [$path, $mode]);
		return parent::fopen($path, $mode);
	}

	public function writeStream(string $path, $stream, ?int $size = null): int {
		$this->t('writeStream', [$path, $size]);
		return parent::writeStream($path, $stream, $size);
	}

	public function file_put_contents(string $path, mixed $data): int|float|false {
		$this->t('file_put_contents', [$path]);
		return parent::file_put_contents($path, $data);
	}

	public function unlink(string $path): bool {
		$this->t('unlink', [$path]);
		return parent::unlink($path);
	}

	public function rmdir(string $path): bool {
		$this->t('rmdir', [$path]);
		return parent::rmdir($path);
	}

	public function rename(string $source, string $target): bool {
		$this->t('rename', [$source, $target]);
		return parent::rename($source, $target);
	}

	public function copy(string $source, string $target): bool {
		$this->t('copy', [$source, $target]);
		return parent::copy($source, $target);
	}

	public function touch(string $path, ?int $mtime = null): bool {
		$this->t('touch', [$path, $mtime]);
		return parent::touch($path, $mtime);
	}

	public function moveFromStorage(IStorage $sourceStorage, string $sourceInternalPath, string $targetInternalPath): bool {
		$this->t('moveFromStorage', [$sourceStorage->getId(), $sourceInternalPath, $targetInternalPath]);
		return parent::moveFromStorage($sourceStorage, $sourceInternalPath, $targetInternalPath);
	}

	public function copyFromStorage(IStorage $sourceStorage, string $sourceInternalPath, string $targetInternalPath): bool {
		$this->t('copyFromStorage', [$sourceStorage->getId(), $sourceInternalPath, $targetInternalPath]);
		return parent::copyFromStorage($sourceStorage, $sourceInternalPath, $targetInternalPath);
	}

	public function isDeletable(string $path): bool {
		$this->t('isDeletable', [$path]);
		return parent::isDeletable($path);
	}

	public function getLocalFile(string $path): string|false {
		$this->t('getLocalFile', [$path]);
		return parent::getLocalFile($path);
	}

	public function __call(string $method, array $args) {
		$this->t('__call:' . $method, $args);
		return parent::__call($method, $args);
	}
}
