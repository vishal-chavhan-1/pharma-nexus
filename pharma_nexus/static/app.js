// Pharma Nexus — small vanilla JavaScript helpers.

// New sale page: add/remove medicine lines.
(function () {
  var addButton = document.getElementById("add-line");
  var linesBox = document.getElementById("sale-lines");
  if (!addButton || !linesBox) return;

  addButton.addEventListener("click", function () {
    var first = linesBox.querySelector(".sale-line");
    var clone = first.cloneNode(true);
    clone.querySelector("select").value = "";
    clone.querySelector('input[name="quantity"]').value = 1;
    linesBox.appendChild(clone);
  });

  linesBox.addEventListener("click", function (event) {
    if (!event.target.classList.contains("remove-line")) return;
    var lines = linesBox.querySelectorAll(".sale-line");
    if (lines.length > 1) {
      event.target.closest(".sale-line").remove();
    }
  });
})();
