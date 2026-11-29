<?php
declare(strict_types=1);
namespace OCA\EvidenceArchive\AppInfo;

use OCA\EvidenceArchive\Mount\MountProvider;
use OCP\AppFramework\App;
use OCP\AppFramework\Bootstrap\IBootContext;
use OCP\AppFramework\Bootstrap\IBootstrap;
use OCP\AppFramework\Bootstrap\IRegistrationContext;
use OCP\Files\Config\IMountProviderCollection;

class Application extends App implements IBootstrap {
	public const APP_ID = 'evidencearchive';
	public function __construct() { parent::__construct(self::APP_ID); }
	public function register(IRegistrationContext $context): void {}
	public function boot(IBootContext $context): void {
		// Public API: IMountProviderCollection::registerProvider
		$context->injectFn(function (IMountProviderCollection $c, MountProvider $p): void {
			$c->registerProvider($p);
		});
	}
}
