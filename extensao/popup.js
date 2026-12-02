document.addEventListener('DOMContentLoaded', async () => {
  const urlInput = document.getElementById('url');
  const langInput = document.getElementById('lang');
  const commentInput = document.getElementById('comment');
  const captureHtmlInput = document.getElementById('captureHtml');
  const captureHint = document.getElementById('captureHint');
  const saveBtn = document.getElementById('saveBtn');
  const statusDiv = document.getElementById('status');

  // Get active tab
  let [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url) return;

  urlInput.value = tab.url;

  let urlObj = null;
  try {
    urlObj = new URL(tab.url);
  } catch (e) {
    captureHtmlInput.disabled = true;
    return;
  }

  let lang = "";
  const isHttp = urlObj.protocol === "http:" || urlObj.protocol === "https:";
  const wikiMatch = urlObj.hostname.match(/([\w-]+)(?:\.m)?\.wikipedia\.org$/i);

  if (!isHttp) {
    captureHtmlInput.disabled = true;
    captureHint.textContent = "Disponível apenas em páginas http(s).";
  } else if (wikiMatch) {
    lang = wikiMatch[1];
    langInput.value = lang;
    captureHtmlInput.disabled = true;
    captureHint.textContent = "A Wikipédia já usa a API oficial com MathML e imagens.";
  } else {
    // Inject script to get <html lang>
    try {
      let results = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: () => {
          let htmlTag = document.documentElement;
          return htmlTag ? htmlTag.getAttribute('lang') : null;
        }
      });
      if (results && results[0] && results[0].result) {
        lang = results[0].result.split('-')[0].toLowerCase();
        langInput.value = lang;
      }
    } catch (e) {
      console.error("Could not inject script to get language", e);
    }
  }

  saveBtn.addEventListener('click', async () => {
    let finalUrl = urlInput.value;
    let finalLang = langInput.value.trim();
    let finalComment = commentInput.value.trim();
    let htmlContent = "";

    saveBtn.disabled = true;
    statusDiv.style.color = "#333333";

    if (captureHtmlInput && captureHtmlInput.checked && !captureHtmlInput.disabled) {
      statusDiv.textContent = "Capturando texto da aba...";
      try {
        let capResults = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => {
            const MAX_CHARS = 850000;
            const clone = document.documentElement.cloneNode(true);
            const ruido = clone.querySelectorAll(
              'script:not([type="application/ld+json"]):not(#__NEXT_DATA__), style, svg, canvas, iframe, noscript, video, audio, link[rel="stylesheet"], link[rel="preload"]'
            );
            ruido.forEach(el => el.remove());
            clone.querySelectorAll('[src^="data:"], [srcset], [style]').forEach(el => {
              const src = el.getAttribute('src');
              if (src && src.startsWith('data:')) {
                el.removeAttribute('src');
              }
              el.removeAttribute('srcset');
              el.removeAttribute('style');
            });

            let serialized = "<!DOCTYPE html>\n" + clone.outerHTML;
            if (serialized.length <= MAX_CHARS) {
              return serialized;
            }

            // Fallback ultra-enxuto para páginas gigantes (>850 KB mesmo sem scripts)
            const foco = clone.querySelector('article, main, [role="main"]') || clone.body || clone;
            const langAttr = document.documentElement.getAttribute('lang') || '';
            const titleTxt = document.title || '';
            const miolo = foco.innerHTML.slice(0, MAX_CHARS - 1024);
            return `<!DOCTYPE html><html lang="${langAttr}"><head><meta charset="utf-8"><title>${titleTxt}</title></head><body><article>${miolo}</article></body></html>`;
          }
        });
        if (capResults && capResults[0] && capResults[0].result) {
          htmlContent = capResults[0].result;
        } else {
          throw new Error("Não foi possível ler o HTML da aba.");
        }
      } catch (err) {
        statusDiv.style.color = "red";
        statusDiv.textContent = "Erro ao capturar página: " + err.message;
        saveBtn.disabled = false;
        return;
      }
    }

    statusDiv.textContent = "Salvando...";

    chrome.runtime.sendMessage({
      action: "saveLink",
      data: {
        url: finalUrl,
        lang: finalLang,
        comment: finalComment,
        htmlContent: htmlContent
      }
    }, (response) => {
      if (chrome.runtime.lastError) {
        statusDiv.style.color = "red";
        statusDiv.textContent = "Erro: " + chrome.runtime.lastError.message;
        saveBtn.disabled = false;
        return;
      }

      if (response && response.success) {
        statusDiv.style.color = "green";
        const dados = response.data || {};
        if (dados.duplicate) {
          statusDiv.textContent = "Link já estava na fila!";
        } else if (dados.upgraded) {
          statusDiv.textContent = "Fila atualizada com o conteúdo da página!";
        } else if (dados.saved_html) {
          statusDiv.textContent = "Salvo com conteúdo da página!";
        } else {
          statusDiv.textContent = "Salvo com sucesso!";
        }
        setTimeout(() => window.close(), 1500);
      } else {
        statusDiv.style.color = "red";
        statusDiv.textContent = "Erro: " + (response ? response.error : "Desconhecido");
        saveBtn.disabled = false;
      }
    });
  });
});
