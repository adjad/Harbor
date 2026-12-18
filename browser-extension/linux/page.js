/*
 * The half that runs in a page, in the extension's own world where page scripts cannot
 * reach it. background.js injects it into the top frame and calls HarborPage.run().
 *
 * IMPORTANT rules:
 * - An element's description is built by describe() and nowhere else: for reading, for the
 *   card, and again at the moment of acting. Nothing waits between that last check and the
 *   action, so no page script can run in between.
 * - What a person typed leaves the page only as a form's `fields`, for the card.
 * - Page names such as <input name="action"> hide a form's own properties, so forms and the
 *   document are read through get() and attr(), never directly.
 * - Only an answer of {unknown: true} may mean that something happened; {error} never does.
 */
'use strict';

(function () {
  const NODE = typeof module !== 'undefined' && module.exports;
  const pick = (name, file) => NODE ? require(file) : globalThis[name];
  const F = pick('HarborPrivateFilter', '../shared/private-filter.js');
  const LIVE = pick('HarborLiveAcquisition', '../shared/live-acquisition.js');
  const VIEW = pick('HarborModelView', '../shared/model-view.js');
  const A = pick('HarborAddress', './address.js');

  const LIMIT = {elements: 80, controls: 40, elementUnits: 60000, label: 300, option: 200, options: 100,
    looked: 20000, fields: 200, formUnits: 20000};
  // At most 3 bytes a character in UTF-8, so never more than 128 KB.
  const CHUNK = 40000;
  const CANDIDATES = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=tab],[role=menuitem]';
  const BUTTON_INPUTS = new Set(['button', 'submit', 'reset', 'image']);
  const TEXT_INPUTS = new Set(['text', 'search', 'email', 'tel', 'url', 'number', 'date', 'datetime-local',
    'month', 'week', 'time']);
  // Words that make a button more than a click. Not fewer than service/browser/link/tools.py has.
  const SENDS = new RegExp('\\b(?:send|post|publish|submit|buy|order|pay|payment|purchase|check ?out|book|reserve|' +
    'confirm|reply|share|place|donate|subscribe|apply|transfer|sign ?up|register|comment|tweet|invite|bid|vote|' +
    'approve|authori[sz]e|withdraw|allow|log ?in|sign ?in|agree|accept|grant)\\b' +
    // The same words on pages in other languages, as service/browser/link/tools.py has them.
    '|(?:^|[^a-z\u00c0-\u024f])(?:comprar|pagar|enviar|confirmar|reservar|pedir|publicar|aceptar|aceitar|acheter|payer|envoyer|commander|confirmer|r[eé]server|publier|valider|accepter|kaufen|bezahlen|zahlen|senden|absenden|bestellen|best[aä]tigen|buchen|ver[oö]ffentlichen|akzeptieren|acquista|compra|paga|invia|conferma|prenota|ordina|accetta|kopen|betalen|versturen|verzenden|bevestigen|boeken|k[oö]p|betala|skicka|bekr[aä]fta|kup|zap[lł]a[cć]|wy[sś]lij|potwierd[zź]|sat[iı]n al|[oö]de|g[oö]nder|onayla)(?![a-z\u00c0-\u024f])' +
    '|(?:купить|оплатить|отправить|подтвердить|заказать|опубликовать|购买|購買|支付|付款|提交|确认|確認|下单|下單|发送|發送|发布|購入|注文|送信|予約|投稿|구매|결제|보내기|제출|확인|주문|شراء|ادفع|إرسال|تأكيد|खरीदें|भुगतान|भेजें)', 'i');
  // Code boxes and card details that private-filter.js does not name.
  const CODE_FIELD = new RegExp('\\b(?:verification|security|log ?in|sign.?in|authentication|auth|access|confirmation|sms|' +
    '[0-9].?digit)[ _-]?code\\b|^(?:enter (?:the |your )?)?code$|\\bexp(?:iry|iration)\\b|\\bmm ?/ ?yy', 'i');
  // Secret words and answers kept for getting into an account, and the words for a password or
  // a code, in the languages people here are likeliest to meet. Tried on names without accents
  // and in small letters. It may refuse a harmless box: the person then fills it in.
  const ACCOUNT_SECRET = new RegExp([
    '(?:recovery|seed|secret|backup|wallet|security|mnemonic)[ _-]*(?:phrase|key|codes?|words?|answer|question)|mnemonic',
    'memorable[ _-]*(?:word|information|info|name|date|place|answer)|maiden[ _-]*name|secret[ _-]*recovery',
    // Spanish, Portuguese
    '(?:frase|respuesta|resposta|pregunta|pergunta|palabras?|palavras?)[ _-]*(?:de[ _-]*)?(?:la[ _-]*)?' +
      '(?:semilla|semente|recuperac|secret|segur|memora|mnemo|passe)|frase[ _-]*clave|contrasena|senha\\b',
    '(?:clave|chave)[ _-]*(?:de[ _-]*)?(?:recuperac|segur|secret|privad|acces|acess)|' +
      'codigo[ _-]*(?:de[ _-]*)?(?:verifica|segur|acces|acess|confirma|recuperac)',
    // French
    '(?:phrase|reponse|question|mots?|cle|code)[ _-]*(?:de[ _-]*|d.)?(?:recuperation|secrete?|securite|passe|graine|mnemo|' +
      'memorable|privee|verification|acces|confirmation)',
    // Italian
    '(?:frase|risposta|domanda|parola|parole|chiave|codice)[ _-]*(?:di[ _-]*|d.)?(?:recupero|segret|sicurezza|seed|mnemo|' +
      'memorabil|accesso|privata|verifica|conferma)|parola[ _-]*d.ordine',
    // German, Dutch
    'wiederherstellungs|seed[ _-]*phrase|sicherheits[ _-]*(?:antwort|frage|code|wort|schlussel|nummer)|' +
      'geheim\\w*[ _-]*(?:antwort|frage|wort|zahl|nummer|code|zin|vraag|antwoord|woord)|merkwort|passwort|kennwort|losungswort|' +
      '(?:bestatigungs|verifizierungs|zugangs|prufungs)[ _-]*code|prufziffer|kartennummer',
    'herstel[ _-]*(?:zin|code|sleutel|woord)|beveiligings[ _-]*(?:vraag|antwoord|code)|wachtwoord|' +
      '(?:verificatie|controle|toegangs)[ _-]*code|kaartnummer',
    // Polish, Turkish
    'fraz\\w* (?:odzysk|bezpiecz|seed)|has[lł]o|(?:pytanie|odpowiedz)[ _-]*(?:na[ _-]*pytanie[ _-]*)?(?:zabezp|pomocnicz|bezpiecz)|' +
      'kod[ _-]*(?:weryfik|bezpiecz|odzysk|potwierdz)|s[lł]owo[ _-]*bezpiecz',
    'kurtarma|guvenlik[ _-]*(?:soru|yan[iı]t|cevap|cevab|kod|kelime)|gizli[ _-]*(?:soru|cevap|yan[iı]t|kelime)|sifre|parolan[iı]z|' +
      '(?:dogrulama|onay)[ _-]*kod',
    // Russian
    '(?:сид|seed).?фраз|фраз\\S* (?:восстан|безопас)|секретн\\S* (?:слов|фраз|вопрос|ответ|ключ|код)|' +
      'контрольн\\S* (?:вопрос|ответ|слов)|кодов\\S* слов|парол|мнемо|код\\S* (?:подтвер|провер|доступ|безопас|восстан|из)',
    // Chinese, Japanese, Korean
    '助[记記][词詞]|[恢回][复復].{0,2}(?:短[语語]|密[钥鑰]|[码碼]|[词詞])|[种種]子.{0,2}(?:短[语語]|[词詞])|私[钥鑰]|密[码碼]|口令|密保|' +
      '安全.{0,2}(?:[问問][题題]|答案|[码碼])|(?:[验驗][证證]|校[验驗]|[动動][态態])[码碼]|卡[号號]',
    '(?:リカバリー|復元|シード|バックアップ).{0,2}(?:フレーズ|キー|コード|ワード)|ニーモニック|秘密の|秘密鍵|合言葉|合い言葉|パスワード|暗証|' +
      '(?:認証|確認|セキュリティ).{0,2}(?:コード|番号|質問|答え|回答)|カード番号',
    '(?:복구|시드|백업) ?(?:구문|문구|키|코드|단어)|니모닉|비밀 ?(?:번호|질문|답|단어|문구|키)|보안 ?(?:질문|답|코드|문자)|' +
      '(?:인증|확인) ?(?:번호|코드)|암호|카드 ?번호',
    // Arabic, Hindi
    '(?:عبارة|كلمة|كلمات) (?:الاسترداد|الاستعادة|السر|سر|المرور|مرور)|سؤال (?:الأمان|الامان|سري)|(?:رمز|كود) ' +
      '(?:التحقق|الأمان|الامان|التأكيد|الاسترداد)|(?:إجابة|اجابة|جواب) (?:سؤال|الأمان|الامان|سري)',
    'पासवर्ड|(?:सुरक्षा|गुप्त) ?(?:प्रश्न|सवाल|उत्तर|जवाब|कोड|शब्द)|रिकवरी|(?:सत्यापन|पुष्टि) ?कोड|ओटीपी',
  ].join('|'), 'i');
  const plain = name => name.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').normalize('NFKC').toLowerCase();
  // Characters a card would not show as they are.
  const UNSHOWABLE = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/;

  function create(win) {
    const doc = win.document;
    const getters = new Map();
    /* A property as the browser defines it, whatever the page has named its fields. */
    function get(type, name, el) {
      const id = type + '.' + name;
      if (!getters.has(id)) getters.set(id, Object.getOwnPropertyDescriptor(win[type].prototype, name).get);
      return getters.get(id).call(el);
    }
    const attr = (el, name) => win.Element.prototype.getAttribute.call(el, name);
    const parent = el => get('Node', 'parentElement', el);
    const base = () => get('Node', 'baseURI', doc);
    const here = () => win.location.href;

    // -- one load of one page -------------------------------------------------------

    let page = null, address = null, count = 0, elements = new Map(), refs = new WeakMap(), reading = '';
    /* A page that changes its address without loading counts as another page. */
    function current() {
      if (page === null || address !== here()) {
        page = Array.from(win.crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
        address = here();
        elements = new Map();
        refs = new WeakMap();
        reading = '';
      }
      return page;
    }
    function refOf(el) {
      if (!refs.has(el)) {
        refs.set(el, 'e' + ++count);
        elements.set('e' + count, new WeakRef(el));
      }
      return refs.get(el);
    }

    // -- words and visibility ---------------------------------------------------------

    const cut = (value, max) => value.length <= max ? value
      : value.slice(0, max).replace(/[\ud800-\udbff]$/, '') + '…';
    const tidy = (value, max) => cut(F.redact(value || ''), max);
    const style = el => win.getComputedStyle(el);

    function excluded(el) {
      try { return F.exclusionReason(el, style(el)); } catch (_) { return 'unreadable'; }
    }
    /* Shown to the person: itself, and everything around it. */
    function visible(el) {
      if (!el.isConnected || el.closest('[hidden],[inert],[aria-hidden="true"]') ||
          !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
      const box = el.getBoundingClientRect();
      if (box.width < 2 || box.height < 2 || box.right + win.scrollX <= 0 || box.bottom + win.scrollY <= 0) return false;
      for (let up = parent(el); up; up = parent(up)) {
        if (excluded(up)) return false;
        const css = style(up), area = win.Element.prototype.getBoundingClientRect.call(up);
        if (/hidden|clip/.test(css.overflow) && (area.width < 2 || area.height < 2)) return false;
      }
      return true;
    }
    function words(el, depth = 0) {
      let out = '';
      for (const child of get('Node', 'childNodes', el)) {
        if (child.nodeType === 3) out += child.nodeValue;
        else if (child.nodeType === 1 && depth < 20 && !excluded(child)) {
          out += ' ' + (child.tagName === 'IMG' ? attr(child, 'alt') || '' : words(child, depth + 1)) + ' ';
        }
      }
      return out;
    }
    const own = (el, ...names) => names.map(name => attr(el, name) || '');

    /* Every name a control goes by, the one to show first. */
    function namesOf(el, kind) {
      const isInput = el.tagName === 'INPUT';
      let found;
      if (kind === 'link' || (kind === 'button' && !isInput)) {
        found = [words(el), ...own(el, 'aria-label', 'title')];
      } else if (kind === 'button') {
        found = [el.type === 'image' ? attr(el, 'alt') || '' : el.value, ...own(el, 'aria-label', 'title'),
          el.type === 'submit' ? 'Submit' : el.type === 'reset' ? 'Reset' : ''];
      } else {
        const labels = Array.from(el.labels || [], label => words(label));
        for (const id of (attr(el, 'aria-labelledby') || '').split(/\s+/).filter(Boolean)) {
          const label = win.Document.prototype.getElementById.call(doc, id);
          if (label) labels.push(words(label));
        }
        found = [...labels, ...own(el, 'aria-label', 'placeholder', 'title', 'name')];
      }
      return found.map(name => F.normalize(name)).filter(Boolean);
    }

    // -- what is never touched ----------------------------------------------------------

    /* Password, card, one-time-code and file boxes, by type, name, label or masking. */
    function secretField(el) {
      if (['password', 'file', 'hidden'].includes(el.type)) return true;
      const names = [...namesOf(el, 'field'), ...own(el, 'name', 'id')].filter(Boolean);
      // private-filter.js judges an <input>; a text area or a list is put to it as one.
      const asInput = {tagName: 'INPUT', hasAttribute: () => false,
        getAttribute: name => name === 'autocomplete' ? attr(el, 'autocomplete') : name === 'name' ? names.join(' ') : null};
      const masked = style(el).webkitTextSecurity;
      return F.exclusionReason(asInput, null) === 'secret_control' || names.some(name => CODE_FIELD.test(name) || ACCOUNT_SECRET.test(plain(name))) ||
        (TEXT_INPUTS.has(el.type) && el.maxLength === 1) || Boolean(masked && masked !== 'none');
    }
    const consequential = (url, names) => {
      const site = A.school(here()) ? 'canvas' : 'generic';
      return names.some(name => VIEW.consequentialReasons(null, name, site).length > 0) ||
        (url !== null && VIEW.consequentialReasons(url, '', site).length > 0);
    };
    /* A link is listed only when its whole address can be shown. */
    function linkAddress(href) {
      const url = A.usable(href, base());
      if (url === null || (url.hash && F.looksSecret(url.hash, {anyMatch: true}))) return null;
      const plain = new URL(url.href);
      plain.hash = '';
      return F.safeURL(plain.href).url === null ? null : url;
    }

    // -- forms ------------------------------------------------------------------------------

    /* The form this button would submit, or null. */
    function formOf(el) {
      const submitter = el.tagName === 'BUTTON' ? el.type === 'submit' : ['submit', 'image'].includes(el.type);
      const form = submitter ? el.form : null;
      return form && methodOf(el, form) !== 'dialog' ? form : null;
    }
    function methodOf(el, form) {
      const said = (attr(el, 'formmethod') || attr(form, 'method') || '').toLowerCase();
      return ['post', 'dialog'].includes(said) ? said : 'get';
    }
    /* Where it goes, as written by the page: any scheme, any place. */
    function destination(el, form) {
      const said = attr(el, 'formaction') || attr(form, 'action');
      try { return new URL(said || here(), said ? base() : undefined); } catch (_) { return null; }
    }
    /* {url, method, fields}, everything that would go, or null when any of it cannot be
     * shown. A box with no name is shown too: the browser would not send it, a script may. */
    function formData(el, form) {
      const to = destination(el, form), method = methodOf(el, form);
      if (to === null || A.usable(to.href) === null || el.type === 'image') return null;
      if (method === 'get') to.search = '';       // the browser replaces it with the fields
      to.hash = '';
      if (F.safeURL(to.href).url === null) return null;
      const fields = [];
      let units = 0;
      const add = (label, value) => {
        const plain = value.replace(/\s+/g, ' ').trim();
        if (UNSHOWABLE.test(value) || F.redact(value) !== plain) return false;
        units += label.length + value.length;
        fields.push({label, value});
        return fields.length <= LIMIT.fields && units <= LIMIT.formUnits;
      };
      for (const field of get('HTMLFormElement', 'elements', form)) {
        const tag = field.tagName, type = field.type;
        if (tag === 'FIELDSET' || tag === 'OUTPUT' || tag === 'OBJECT') continue;
        if (!['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(tag)) return null;      // a page's own kind of field
        if (tag === 'BUTTON' || BUTTON_INPUTS.has(type)) {
          if (field === el && field.name && !add(tidy(field.name, LIMIT.label), field.value)) return null;
          continue;
        }
        if (field.matches(':disabled')) continue;
        if ((type !== 'hidden' && secretField(field)) || attr(field, 'dirname') !== null) return null;
        const label = tidy(type === 'hidden' ? field.name : namesOf(field, 'field')[0], LIMIT.label);
        let values = [field.value];
        if (type === 'checkbox' || type === 'radio') values = field.checked ? [field.value] : [];
        if (tag === 'SELECT') {
          values = Array.from(field.selectedOptions).filter(option => !option.disabled)
            .map(option => option.text === option.value ? option.value : option.text + ' [' + option.value + ']');
        }
        if (!field.name) values = values.filter(Boolean);
        for (const value of values) if (!add(label, value)) return null;
      }
      return {url: to.href, method, fields};
    }

    // -- one element --------------------------------------------------------------------------

    function kindOf(el) {
      const tag = el.tagName;
      if (tag === 'A') return attr(el, 'href') === null || attr(el, 'href').trim() === '#' ? 'button' : 'link';
      if (tag === 'SELECT') return el.multiple ? null : 'choice';
      if (tag === 'TEXTAREA') return 'field';
      if (tag !== 'INPUT') return 'button';
      if (BUTTON_INPUTS.has(el.type)) return 'button';
      if (el.type === 'checkbox' || el.type === 'radio') return 'choice';
      return TEXT_INPUTS.has(el.type) ? 'field' : null;
    }
    /* A list's words, without those that stand for two entries. */
    function optionsOf(el) {
      if (el.type === 'checkbox') return ['on', 'off'];
      if (el.type === 'radio') return ['on'];
      const all = Array.from(el.options).filter(o => !o.disabled && !o.matches('optgroup[disabled] *'))
        .map(o => tidy(o.text, LIMIT.option));
      return all.filter(o => o && !o.includes(F.MARK) && all.indexOf(o) === all.lastIndexOf(o)).slice(0, LIMIT.options);
    }
    /* {element, url}, or {error}: 'gone' when it is not there to be used, 'forbidden' when
     * Harbor never touches it. */
    function describe(el, whole) {
      const kind = kindOf(el);
      if (kind === null && el.tagName === 'INPUT' && secretField(el)) return {error: 'forbidden'};
      if (kind === null || !visible(el)) return {error: 'gone'};
      if (el.matches(':disabled') || attr(el, 'aria-disabled') === 'true' || (kind === 'field' && el.readOnly)) {
        return {error: 'gone'};
      }
      if ((kind === 'field' || kind === 'choice') && secretField(el)) return {error: 'forbidden'};
      const names = namesOf(el, kind);
      const label = tidy(names[0], LIMIT.label);
      if (!label) return {error: 'gone'};
      let url = null;
      if (kind === 'link') {
        url = linkAddress(attr(el, 'href'));
        if (url === null || attr(el, 'download') !== null) return {error: 'forbidden'};
      }
      // A button inside a link would also follow the link, which no card would say.
      const around = parent(el);
      if (kind !== 'link' && around && around.closest('a[href]')) return {error: 'forbidden'};
      const form = kind === 'button' ? formOf(el) : null;
      const to = form && destination(el, form);
      if (consequential(url && url.href, names) || (to && (consequential(to.href, []) ||
          (/^https?:$/.test(to.protocol) && A.usable(to.href) === null)))) return {error: 'forbidden'};
      const submits = kind === 'button' && (form !== null || names.some(name => SENDS.test(name)));
      const element = {ref: refOf(el), kind, label, site: win.location.origin, submits};
      if (url) element.url = url.href;
      if (kind === 'choice') element.options = optionsOf(el);
      if (whole && submits) element.form = form ? formData(el, form) : null;
      return {element, url};
    }
    function same(a, b) {
      if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') return a === b;
      const keys = Object.keys(a);
      return Array.isArray(a) === Array.isArray(b) && keys.length === Object.keys(b).length &&
        keys.every(key => Object.hasOwn(b, key) && same(a[key], b[key]));
    }

    // -- reading ----------------------------------------------------------------------------------

    /* The elements worth offering: buttons and boxes first, then links, those in the main
     * part of the page before the others; given in the order they stand. */
    function offered() {
      const found = Array.from(win.Document.prototype.querySelectorAll.call(doc, CANDIDATES))
        .slice(0, LIMIT.looked).filter(el => el instanceof win.HTMLElement);
      const inMain = el => el.closest('main,[role=main],article') !== null;
      const links = found.filter(el => kindOf(el) === 'link'), rest = found.filter(el => kindOf(el) !== 'link');
      const chosen = new Map();
      let units = 0;
      const take = (list, most) => {
        for (const el of list) {
          if (chosen.size >= most) return;
          if (chosen.has(el)) continue;
          const {element} = describe(el, false);
          const size = element ? JSON.stringify(element).length : 0;
          if (element && units + size <= LIMIT.elementUnits) { chosen.set(el, element); units += size; }
        }
      };
      take(rest.filter(inMain), LIMIT.controls);
      take(rest, LIMIT.controls);
      take(links.filter(inMain), LIMIT.elements);
      take(links, LIMIT.elements);
      take(rest, LIMIT.elements);
      return found.filter(el => chosen.has(el)).map(el => chosen.get(el));
    }
    function asText(blocks) {
      const lines = [];
      for (const block of blocks) {
        if (block.kind === 'heading') lines.push('#'.repeat(block.level) + ' ' + block.text);
        else if (block.kind === 'text') lines.push(block.text);
        else if (block.kind === 'table') lines.push(...block.rows.map(row => row.join(' | ')));
      }
      return lines.join('\n');
    }
    function slice(from) {
      let end = Math.min(from + CHUNK, reading.length);
      if (end < reading.length && /[\ud800-\udbff]/.test(reading[end - 1])) end -= 1;
      return {text: reading.slice(from, end), next: end < reading.length ? end : null};
    }
    function read() {
      const got = JSON.parse(LIVE.collect(doc, win)), {stats} = got;
      const frames = Array.from(win.Document.prototype.querySelectorAll.call(doc, 'iframe,frame')).some(frame => {
        const box = frame.getBoundingClientRect();
        return box.width > 100 && box.height > 100;
      });
      reading = asText(got.blocks);
      return {data: {page, url: A.shown(here()), title: got.title, ...slice(0),
        partial: stats.truncated || stats.shadow_roots > 0 || stats.editable_document || frames,
        removed: Object.values(stats.redactions).reduce((sum, n) => sum + n, 0), elements: offered()}};
    }

    // -- acting ------------------------------------------------------------------------------------

    function set(el, type, name, value) {
      // The browser's own setter: page code that watches the property then sees the event.
      Object.getOwnPropertyDescriptor(win[type].prototype, name).set.call(el, value);
    }
    function changedBy(el) {
      for (const name of ['input', 'change']) el.dispatchEvent(new win.Event(name, {bubbles: true}));
    }
    /* Whether the box would hold exactly this text, tried on a copy that is not in the page. */
    function holds(el, text) {
      if (el.maxLength >= 0 && text.length > el.maxLength) return false;
      if (el.tagName === 'TEXTAREA') return true;
      const copy = win.Document.prototype.createElement.call(doc, 'input');
      copy.type = el.type;
      copy.value = text;
      return copy.value === text;
    }
    const act = {
      click(el, element, url) {
        if (element.kind !== 'link' && element.kind !== 'button') return 'unsupported';
        if (element.submits && !element.form) return 'forbidden';
        // A link is followed to the address on the card, whatever the page does on a click.
        return () => url ? win.location.assign(url.href) : win.HTMLElement.prototype.click.call(el);
      },
      type(el, element, url, args) {
        if (element.kind !== 'field') return 'unsupported';
        const text = args.text.replace(/\r\n?/g, '\n');
        if (!holds(el, text)) return 'failed';
        return () => {
          set(el, el.tagName === 'TEXTAREA' ? 'HTMLTextAreaElement' : 'HTMLInputElement', 'value', text);
          changedBy(el);
        };
      },
      choose(el, element, url, args) {
        if (element.kind !== 'choice') return 'unsupported';
        if (!element.options.includes(args.option)) return 'gone';
        if (el.tagName === 'INPUT') {
          return () => { if (el.checked !== (args.option === 'on')) win.HTMLElement.prototype.click.call(el); };
        }
        const option = Array.from(el.options).find(o => !o.disabled && tidy(o.text, LIMIT.option) === args.option);
        return () => { set(el, 'HTMLSelectElement', 'selectedIndex', option.index); changedBy(el); };
      },
    };
    function scroll(to) {
      if (to !== 'up' && to !== 'down') {
        const el = find(to);
        if (el === null) return {error: 'gone'};
        return () => el.scrollIntoView({block: 'center', behavior: 'instant'});
      }
      return () => win.scrollBy({top: (to === 'up' ? -0.85 : 0.85) * win.innerHeight, behavior: 'instant'});
    }
    function find(ref) {
      const el = elements.get(ref)?.deref();
      return el && el.isConnected ? el : null;
    }

    /* {data}, {error: one of the contract's words}, or {unknown: true}. */
    function run(command, args) {
      let begun = false;
      try {
        if (A.usable(here()) === null) return {error: 'private'};
        const now = current();
        if (command === 'look') return {data: {page: now}};
        if (args.page !== undefined && args.page !== now) return {error: 'changed'};
        if (command === 'read') return read();
        if (command === 'more') return args.from > reading.length ? {error: 'unsupported'} : {data: slice(args.from)};
        let step;
        if (command === 'scroll') {
          step = scroll(args.to);
        } else {
          const el = find(args.ref);
          if (el === null) return {error: 'gone'};
          const told = describe(el, true);
          if (told.error) return told;
          if (command === 'describe') return {data: told.element};
          if (!same(told.element, args.expect)) return {error: 'changed'};
          step = act[command](el, told.element, told.url, args);
          if (typeof step === 'string') return {error: step};
        }
        if (typeof step !== 'function') return step;
        begun = true;
        step();
        return {data: {}};
      } catch (_) {
        return begun ? {unknown: true} : {error: 'failed'};
      }
    }
    return Object.freeze({run});
  }

  if (NODE) module.exports = {create};
  // Once for each load: a second injection must not give the page a new name.
  else if (!globalThis.HarborPage) globalThis.HarborPage = create(window);
})();
