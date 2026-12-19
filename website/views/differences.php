<?php
$diff = $guide['differences'];
$rows = $diff['table'];
$headings = array_shift($rows);
?>
<section id="differences" aria-labelledby="differences-title">
  <div class="section-top">
    <h2 id="differences-title"><a href="#differences"><?= h($diff['title']) ?></a></h2>
    <?= plainLink('/docs/1.1.0', 'Explore the 1.1 preview') ?>
  </div>
  <table aria-labelledby="differences-title" aria-describedby="difference-scope">
    <thead>
      <tr>
        <?php foreach ($headings as $heading): ?><th scope="col"><?= h($heading) ?></th><?php endforeach ?>
      </tr>
    </thead>
    <tbody>
      <?php foreach ($rows as $row): ?>
        <tr>
          <th scope="row"><?= h(array_shift($row)) ?></th>
          <?php foreach ($row as $mark): ?>
            <?php $supported = $mark === '✅' ?>
            <td><span role="img" aria-label="<?= $supported ? 'Yes' : 'No' ?>"><?= icon($supported ? 'check' : 'close', 20) ?></span></td>
          <?php endforeach ?>
        </tr>
      <?php endforeach ?>
    </tbody>
  </table>
  <p id="difference-scope"><?= h($diff['scope']) ?></p>
  <?php foreach ($diff['notes'] as $note): ?><p><?= prose($note) ?></p><?php endforeach ?>
</section>
