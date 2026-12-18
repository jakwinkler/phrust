<?php
/**
 * The resident half of a mixed-isolation pool.
 *
 * Boots once and serves requests assigned to the resident pool.
 */
$bootId = bin2hex(random_bytes(4));

while (phrust_handle_request(static function () use ($bootId): void {
    header('Content-Type: text/plain; charset=utf-8');
    printf("who=worker pid=%d boot=%s uri=%s\n", getmypid(), $bootId, $_SERVER['REQUEST_URI'] ?? '-');
})) {
}
