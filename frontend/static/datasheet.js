// Datenblatt: Drucken und Prüfung, ob eine Seite überläuft oder der Titel keinen Platz für den Balken lässt.
// Wird von der Druckansicht und vom Editor (Live-Vorschau) verwendet.
(function () {
  function check(doc, box) {
    if (!doc) { return []; }
    var full = [], longTitle = false;
    doc.querySelectorAll(".sheet").forEach(function (page) {
      var body = page.querySelector(".sheet-body");
      var over = body && body.scrollHeight > body.clientHeight + 2;
      page.classList.toggle("too-full", !!over);
      if (over) { full.push(page.getAttribute("data-page")); }
      var bar = page.querySelector(".head-bar");
      // Balken unter 10 mm: Titel läuft sonst aus der Seite (Breite unabhängig vom Zoom der Vorschau gemessen)
      if (bar && page.offsetWidth && bar.offsetWidth / page.offsetWidth * 210 < 10) { longTitle = true; }
    });
    var msgs = [];
    if (full.length) {
      msgs.push("Seite " + full.join(", ") + " ist zu voll und wird abgeschnitten (rot umrandet). " +
                "Text kürzen, Zeilen oder Bilder reduzieren oder einen Baustein mit „neue Seite“ beginnen.");
    }
    if (longTitle) {
      msgs.push("Der Titel ist zu lang für eine Zeile, der blaue Balken hat keinen Platz mehr. Titel kürzen " +
                "(Teile davon passen in den Untertitel).");
    }
    if (box) {
      box.textContent = "";
      msgs.forEach(function (m) { var p = document.createElement("p"); p.textContent = m; box.appendChild(p); });
      box.hidden = !msgs.length;
    }
    return msgs;
  }
  window.dsCheck = check;

  // Verschobene Produktbilder (data-offset, mm) und Bildgrößen (data-scale) anwenden. Per Script, weil die CSP
  // Inline-Styles im HTML blockiert.
  function place(doc) {
    (doc || document).querySelectorAll("[data-offset]").forEach(function (img) {
      var xy = img.getAttribute("data-offset").split(" ");
      img.style.transform = "translate(" + xy[0] + "mm, " + xy[1] + "mm)";
    });
    // Bildgröße (Faktor) als CSS-Variable, die Stylesheets rechnen damit Breite/Höhe
    (doc || document).querySelectorAll("[data-scale]").forEach(function (img) {
      img.style.setProperty("--s", img.getAttribute("data-scale"));
    });
    // Zeilenbilder einer Tabelle: ein Faktor für alle Zeilen (Spaltenbreite und Bildhöhe)
    (doc || document).querySelectorAll("[data-rowscale]").forEach(function (t) {
      t.style.setProperty("--rs", t.getAttribute("data-rowscale"));
    });
    fitRowImages(doc || document);
  }
  // Spalte der Zeilenbilder so breit wie das breiteste Bild (statt fester Breite mit viel Leerraum daneben).
  // Gerechnet aus dem Seitenverhältnis und der Höhe aus dem Stylesheet; wartet, bis die Bilder geladen sind.
  var MM = 96 / 25.4;
  function fitRowImages(root) {
    root.querySelectorAll(".art-table").forEach(function (table) {
      var col = table.querySelector("col.c-rowimg");
      if (!col) { return; }
      var imgs = Array.prototype.slice.call(table.querySelectorAll("td.rowimg img"));
      var pending = imgs.filter(function (i) { return !i.complete; });
      if (pending.length) {
        pending.forEach(function (i) { i.addEventListener("load", function () { fitRowImages(table.parentNode); }, { once: true }); });
        return;
      }
      var widest = 0;
      imgs.forEach(function (i) {
        if (!i.naturalWidth || !i.naturalHeight) { return; }
        var h = Math.min(i.naturalHeight, parseFloat(getComputedStyle(i).maxHeight) || i.naturalHeight);
        widest = Math.max(widest, h * i.naturalWidth / i.naturalHeight);
      });
      if (!widest) { return; }
      // + Innenabstand der Zelle (2 × 1,5 mm), höchstens 80 mm
      col.style.width = Math.min(widest + 3 * MM, 80 * MM) + "px";
    });
  }

  window.dsPlace = place;
  place(document);

  document.querySelectorAll("[data-print]").forEach(function (b) {
    b.addEventListener("click", function () { window.print(); });
  });
  if (document.body.classList.contains("ds-print")) {
    window.addEventListener("load", function () {
      check(document.querySelector(".ds-doc"), document.querySelector("[data-warnings]"));
    });
  }
})();
