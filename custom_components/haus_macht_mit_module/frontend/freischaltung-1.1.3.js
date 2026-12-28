/* Das Haus macht mit, Module: Module und Freischaltung. Copyright (c) 2026 Rene Staude. Nur mit gekauftem Schlüssel, siehe LICENSE */
const MODULE = [['ansagen', 'ton', 'Ansagen', 'Dein Haus spricht über deine Lautsprecher.'], ['familie', 'familie', 'Familie', 'Termine, Müll und Einkaufsliste.'], ['zustand', 'puls', 'Hauszustand', 'Was ausgefallen ist und bald leer wird.'], ['mappe', 'mappe', 'Wenn ich ausfalle', 'Die Mappe für den Ernstfall.']];

export default ({ e, ik, K, D }) => ({
  frRuf(was, x = {}) { return this._h.callWS({ type: `${D}/freischaltung/${was}`, eintrag_id: this.m.module.freischaltung.eintrag_id, ...x }); },
  e_module() {
    const f = this.m.module?.freischaltung || {}, mappe = !!this.m.module?.mappe?.darf_ansehen;
    const kopf = f.frei ? '<h2>Alle Module sind freigeschaltet</h2><p>Der Schlüssel gilt für deinen Haushalt und läuft nicht ab.</p>' : '<h2>Vier Module für dein Haus</h2><p>Haus und Räume sind kostenlos. Mit einem Schlüssel öffnest du alle vier Module auf einmal, einmal bezahlt und ohne Abo.</p>';
    const warn = f.beschaedigt ? 'Dein Schlüssel ist nicht mehr lesbar. Trage ihn bitte noch einmal ein. Du findest ihn in der E-Mail zu deinem Kauf.' : f.gesperrt ? 'Dieser Schlüssel gilt nicht mehr, weil der Kauf erstattet wurde.' : '';
    return `<div class="stapel"><div>${kopf}</div>${warn ? `<p class="warn">${warn}</p>` : ''}<ul class="liste">${MODULE.map(([m, i, n, t]) => `<li>${ik(i)}<div><b>${n}</b><span class="leise">${t}</span></div><span class="leise">${f.frei ? 'An' : m === 'mappe' && mappe ? 'Nur lesen' : 'Aus'}</span></li>`).join('')}</ul>${f.frei ? `<div class="reihe"><span class="sp">Dein Schlüssel endet auf ${e(f.schluessel)}.</span>${this.frWeg ? K('frweg', 'Wirklich entfernen', 'z rot', 'data-f="frw"') + K('frdoch', 'Behalten', 't', 'data-f="frb"') : K('frweg', 'Schlüssel entfernen', 't', 'data-f="frw"')}</div>${this.frWeg ? '<p class="leise">Ohne Schlüssel machen die Module Pause. Auch bei Rauch oder Wasser kommt dann keine Ansage. Gelöscht wird nichts.</p>' : ''}` : `<form data-form="frei" class="stapel"><label class="feld">Dein Schlüssel<textarea class="txt" rows="4" maxlength="1000" data-y="fr" data-f="frk" placeholder="MH1-…" autocomplete="off" autocapitalize="characters" spellcheck="false">${e(this.frK || '')}</textarea></label>${this.frFehl ? `<p class="warn" role="alert">${e(this.frFehl)}</p>` : ''}<div class="reihe"><button type="submit" class="k" data-f="fre" ${this.frAn ? 'disabled' : ''}>Freischalten</button><a class="k t" href="https://dashausmachtmit.de/mein-haus/" target="_blank" rel="noopener">Ansehen und kaufen</a></div><p class="leise">Der Schlüssel wird nur hier bei dir geprüft. Es geht nichts nach draußen.</p></form>`}</div>`;
  },
  a_frei() { this.s.tab = 'module'; this.a_einrichten(); },
  a_frdoch() { this.frWeg = false; this.male(); },
  y_fr(x) { this.frK = x.value; if (this.frFehl) { this.frFehl = ''; } },
  frMerken(x) { Object.assign(this.m.module.freischaltung, x); if (this.m.module.mappe) this.m.module.mappe.nur_lesen = !x.frei; },
  async f_frei() {
    if (this.frAn) return; if (!(this.frK || '').trim()) { this.frFehl = 'Füge zuerst deinen Schlüssel ein.'; return this.male(); }
    this.frAn = true; try { const x = await this.frRuf('einloesen', { schluessel: this.frK }); this.frK = this.frFehl = ''; this.frMerken(x); this.ton('Freigeschaltet. Viel Freude damit'); } catch (x) { this.frFehl = x?.message || 'Das hat nicht geklappt.'; } this.frAn = false; this.male();
  },
  async a_frweg() { if (!this.frWeg) { this.frWeg = true; return this.male(); } this.frWeg = false; try { this.frMerken(await this.frRuf('entfernen')); this.ton('Entfernt'); } catch (x) { this.ton(x?.message || 'Das hat nicht geklappt.'); } this.male(); },
});
