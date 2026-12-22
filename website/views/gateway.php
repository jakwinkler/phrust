<?php $gateway = gatewayReport(); ?>
<section id="gateway" aria-labelledby="gateway-title">
  <div class="eyebrow">1.1.0-dev · 22 December 2026</div>
  <div class="section-top">
    <h2 id="gateway-title">PHP-FPM and Phrust workers behind nginx</h2>
    <div class="downloads">
      <a class="button" href="/benchmarks/gateway.csv" download><?= icon('download',16) ?> CSV</a>
      <a class="button" href="/benchmarks/gateway.json"><?= icon('code',16) ?> JSON</a>
    </div>
  </div>
  <p><?= h(GATEWAY_SETUP) ?></p>
  <fieldset class="gateway-metrics">
    <legend>Compare the four paths</legend>
    <?php foreach (GATEWAY_METRICS as $field=>[$name, $unit, , $caption]):
        $table = gatewayTable($field);
        $headings = array_shift($table);
        $maximum = [];
        foreach ($gateway['medians'] as $app=>$group) {
            $maximum[$app] = max(array_column($group, $field));
        }
    ?>
      <input type="radio" name="gateway-metric" id="gateway-<?= $field ?>" <?= $field === 'rps' ? 'checked' : '' ?>>
      <label for="gateway-<?= $field ?>"><?= h($name) ?></label>
      <div class="gateway-panel">
        <p><?= h($caption) ?> · Bars share a scale within each workload.</p>
        <table aria-label="<?= h($name.' in '.$unit.' · '.$caption) ?>">
          <thead><tr>
            <?php foreach ($headings as $heading): ?><th scope="col"><?= h($heading) ?></th><?php endforeach ?>
          </tr></thead>
          <tbody>
            <?php foreach (array_keys(GATEWAY_PATHS) as $i=>$mode): ?>
              <tr>
                <th scope="row"><?= h($table[$i][0]) ?></th>
                <?php foreach (array_keys(GATEWAY_APPS) as $j=>$app):
                    $scale = round(100 * $gateway['medians'][$app][$mode][$field] / $maximum[$app], 2);
                ?>
                  <td>
                    <span class="column-label" aria-hidden="true"><?= h($headings[$j+1]) ?></span>
                    <strong><?= h($table[$i][$j+1]) ?></strong>
                    <span class="track" aria-hidden="true"><span style="width:<?= $scale ?>%"></span></span>
                  </td>
                <?php endforeach ?>
              </tr>
            <?php endforeach ?>
          </tbody>
        </table>
      </div>
    <?php endforeach ?>
  </fieldset>
  <p><?= h(GATEWAY_FINDING) ?></p>
  <details>
    <summary>How we checked <?= number_format($gateway['requests']) ?> requests in <?= count($gateway['runs']) ?> samples</summary>
    <p><?= h(GATEWAY_SCOPE) ?></p>
    <p>Each path ran in every position once. We checked HTTP 200, the full response body and dispatch counters. CPU includes nginx and the active backends. Latency includes queueing. The framework routes used no database, checkout or page cache. The RC1 study below uses a different PHP build and different routes.</p>
  </details>
  <?= plainLink('/docs/1.1.0#gateway', 'See the added latency and CPU per request in the 1.1.0 guide') ?>
</section>
