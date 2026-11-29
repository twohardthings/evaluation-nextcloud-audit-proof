<?php
declare(strict_types=1);
namespace OCA\EvidenceArchive\Mount;

use OCA\EvidenceArchive\Storage\ArchiveStorage;
use OCA\EvidenceArchive\Storage\TracingLocalWrapper;
use OCP\Files\Config\IMountProvider;
use OCP\Files\Storage\IStorageFactory;
use OCP\IGroupManager;
use OCP\IUser;

/**
 * Mounts three test folders for members of group "archive":
 *  /Archive      - logical ArchiveStorage (extends OC\Files\Storage\Common), needsPartFile=false (Candidate B)
 *  /ArchiveA     - same storage class, needsPartFile=true (Candidate A: capture publication rename)
 *  /NaiveWrapped - anti-pattern: observing wrapper around OC\Files\Storage\Local
 */
class MountProvider implements IMountProvider {
	public function __construct(private IGroupManager $groups) {}

	public function getMountsForUser(IUser $user, IStorageFactory $loader): array {
		if (!$this->groups->isInGroup($user->getUID(), 'archive')) {
			return [];
		}
		$uid = $user->getUID();
		// NOTE: OC\Files\Mount\MountPoint is an internal (non-OCP) class; groupfolders uses it too.
		return [
			new \OC\Files\Mount\MountPoint(ArchiveStorage::class, "/$uid/files/Archive",
				['archive' => 'main', 'partfile' => false], $loader, null, null, self::class),
			new \OC\Files\Mount\MountPoint(ArchiveStorage::class, "/$uid/files/ArchiveA",
				['archive' => 'partA', 'partfile' => true], $loader, null, null, self::class),
			new \OC\Files\Mount\MountPoint(
				new TracingLocalWrapper(['storage' => new \OC\Files\Storage\Local(['datadir' => '/var/www/archive/naive'])]),
				"/$uid/files/NaiveWrapped", null, $loader, null, null, self::class),
		];
	}
}
