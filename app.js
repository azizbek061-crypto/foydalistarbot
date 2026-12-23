// Saytdagi test to'lov oynasini botdagi balans bilan almashtiradi
const tg = window.Telegram.WebApp; tg.ready(); tg.expand();
const call = async body => {
  const r = await fetch('/api', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({init: tg.initData, ...body})});
  return r.json();
};
payment = async function () {
  show('<h2>Balansdan to‘lash</h2><p id="bal">Yuklanmoqda…</p><button class="p" id="buy">Sotib olish · ' + som(total()) + '</button><div id="msg" role="alert"></div>');
  const msg = $('#msg'), btn = $('#buy'), line = $('#bal');
  try { const d = await call({}); line.textContent = d.error || 'Balans: ' + som(d.bal); }
  catch { line.textContent = 'Server javob bermadi. Botdan qayta oching.'; }
  btn.onclick = async e => {
    e.stopPropagation(); btn.disabled = true;
    const items = {}; for (const i in cart) items[P[i].n] = cart[i];
    try {
      const d = await call({items, total: total()});
      if (d.error) { msg.textContent = d.error; btn.disabled = false; return; }
      for (const k in cart) delete cart[k];
      badge(); line.textContent = 'Balans: ' + som(d.bal);
      msg.textContent = d.result.join('; '); btn.remove();
    } catch { msg.textContent = 'Javob kelmadi. Qayta bosishdan oldin botdagi xabarlarni tekshiring.'; }
  };
};
document.querySelector('header small').textContent = '';
