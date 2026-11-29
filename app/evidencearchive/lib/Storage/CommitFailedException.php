<?php
declare(strict_types=1);
namespace OCA\EvidenceArchive\Storage;

/**
 * A commit failed after the content was fully received.
 *
 * Deliberately NOT a GenericFileException: Nextcloud's DAV File::put() catches GenericFileException
 * from writeStream() and, when the stream was read to EOF and no size was announced (chunk assembly
 * MOVE), treats the upload as successful. Any other exception type reaches the client as an error.
 */
class CommitFailedException extends \RuntimeException {
}
