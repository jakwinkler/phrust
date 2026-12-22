<?php
$intro = $guide['intro_video'];
$video = VIDEOS[$intro['key']];
?>
<header class="preview-intro">
  <div>
    <h1><?= h($guide['title']) ?></h1>
    <p class="lead"><?= h($guide['lead']) ?></p>
    <div class="version-note">
      <a href="/docs">Stable installer · <?= h(INSTALL_VERSION) ?> <?= icon('arrow',15) ?></a>
      <?= plainLink(REPO.'/releases/tag/v1.1.0', 'Release notes', 'up') ?>
      <?= plainLink('#http-methods', $guide['method_title'], 'down') ?>
    </div>
    <h2><a href="#single-use-video"><?= h($video['title']) ?></a></h2>
    <p><?= h($intro['summary']) ?></p>
  </div>
  <figure id="single-use-video">
    <?= videoPreview($intro['key']) ?>
    <figcaption>
      <span class="eyebrow">Video · <?= h($video['duration']) ?></span>
      <?= plainLink($video['url'], 'Open MP4', 'up') ?>
    </figcaption>
  </figure>
</header>
<fieldset class="route-picker" id="http-methods">
  <legend><?= h($guide['method_title']) ?></legend>
  <p><?= prose($guide['method_summary']) ?></p>
  <p>Switch between <strong>GET</strong> and <strong>POST</strong> on <code>/catalog/shoes</code> to see which process handles two successive requests.</p>
  <div class="route-grid">
    <?php foreach ($guide['routing'] as $i=>[$verb,$url,$pool,$reason]):
        [$slots,$mode] = $guide['pools'][$pool];
        $fresh = $mode === 'single-use';
    ?>
      <input type="radio" name="example" id="route-<?= $i ?>" aria-describedby="result-<?= $i ?>" <?= $i===0 ? 'checked' : '' ?>>
      <label for="route-<?= $i ?>">
        <b><?= $verb ?></b><code><?= h($url) ?></code><?= icon('arrow',17) ?>
      </label>
      <div class="route-result" id="result-<?= $i ?>">
        <div class="pool-title"><?= icon('layers',19) ?> <?= h($pool) ?> pool · <?= $slots ?> slots <code><?= $mode ?></code></div>
        <h3><?= $fresh ? 'A fresh child for each request' : 'A worker can serve both requests' ?></h3>
        <div class="route-flow">
          <?php foreach ([1, 2] as $request): ?>
            <div>
              <span>Request <?= $request ?></span><?= icon('arrow',16) ?>
              <strong>PHP <?= $fresh && $request === 2 ? 'B' : 'A' ?></strong><?= icon('arrow',16) ?>
              <span><?= $fresh ? 'Exit' : 'Reset' ?></span>
            </div>
          <?php endforeach ?>
        </div>
        <p><?= prose($reason) ?></p>
      </div>
    <?php endforeach ?>
  </div>
</fieldset>
<div class="preview-jumps">
  <?= plainLink('#configuration','See the 32-slot TOML','down') ?>
  <?= plainLink('#fastcgi','Route to PHP-FPM','down') ?>
  <?= plainLink('#gateway','PHP-FPM benchmarks','down') ?>
  <?= plainLink('#try','Test GET and POST','down') ?>
  <?= plainLink('#measurements','Checkout memory','down') ?>
  <?= plainLink('#plans','Deployment checks','down') ?>
</div>
