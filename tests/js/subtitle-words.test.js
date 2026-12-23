import assert from "node:assert/strict";
import test from "node:test";

import { splitIntoWords } from "../../core/static/js/SubtitleTranslationPanel.js";

const wordsIn = (text, language) =>
  splitIntoWords(text, language).filter(({ isWord }) => isWord).map(({ text: word }) => word);

test("finds the words a viewer can click", () => {
  assert.deepEqual(wordsIn("¿Dónde está, Ana?", "es"), ["Dónde", "está", "Ana"]);
  assert.deepEqual(wordsIn("Qu'est-ce que l'été ?", "fr").at(-1), "l'été");
  assert.deepEqual(wordsIn("我喜欢音乐", "zh"), ["我", "喜欢", "音乐"]);
});

test("keeps every character of the line", () => {
  const line = "- ¡Hola!\n  ¿Qué tal?";
  assert.equal(splitIntoWords(line, "es").map(({ text }) => text).join(""), line);
});
