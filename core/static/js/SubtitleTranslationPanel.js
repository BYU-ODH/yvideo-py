export const MAX_TEXT_LENGTH = 500;

export function splitIntoWords(text, language) {
  const segmenter = new Intl.Segmenter(language, { granularity: 'word' });
  return Array.from(segmenter.segment(text), ({ segment, isWordLike }) => ({ text: segment, isWord: isWordLike }));
}

export class SubtitleTranslationPanel {
  // `translate` takes a subtitle track id and a list of texts, and resolves to their translations.
  constructor(translate) {
    this.translate = translate;
    this.pastTranslations = new Map();
    this.latestRequest = 0;

    this.element = document.createElement('section');
    this.element.className = 'subtitle-translation-panel';
    this.element.setAttribute('aria-label', 'Translation');
    this.element.innerHTML = `
      <div class="subtitle-translation-result" aria-live="polite"></div>
      <p class="subtitle-translation-credit">
        Machine translation by
        <a href="https://libretranslate.com/" target="_blank" rel="noopener">LibreTranslate</a>
      </p>
    `;
    this.result = this.element.querySelector('.subtitle-translation-result');
    this.hide();
  }

  show() {
    this.element.hidden = false;
    this.latestRequest++;
    this._showMessage('Click a word, or select a phrase, to translate it.');
  }

  hide() {
    this.element.hidden = true;
    this.latestRequest++;
  }

  async showTranslation(track, texts) {
    const request = ++this.latestRequest;
    if (texts[0].length > MAX_TEXT_LENGTH) {
      this._showMessage('That is too long to translate. Select a shorter phrase.');
      return;
    }
    const sentTexts = texts.filter((text) => text.length <= MAX_TEXT_LENGTH);
    const key = JSON.stringify([track.id, sentTexts]);

    if (!this.pastTranslations.has(key)) {
      this._showMessage('Translating…');
      try {
        this.pastTranslations.set(key, await this.translate(Number(track.id), sentTexts));
      } catch {
        if (request === this.latestRequest) {
          this._showMessage('Translation is unavailable right now.');
        }
        return;
      }
    }
    if (request !== this.latestRequest) return;

    const translations = this.pastTranslations.get(key);
    this.result.replaceChildren(
      ...sentTexts.flatMap((text, index) => {
        const original = this._paragraph('subtitle-translation-original', text);
        original.lang = track.language;
        return [
          original,
          this._paragraph('subtitle-translation-english', translations[index]?.trim() || 'No translation found'),
        ];
      }),
    );
  }

  _showMessage(message) {
    this.result.replaceChildren(this._paragraph('subtitle-translation-message', message));
  }

  _paragraph(className, text) {
    const paragraph = document.createElement('p');
    paragraph.className = className;
    paragraph.textContent = text;
    return paragraph;
  }
}
