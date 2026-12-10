const district = document.querySelector("#district");
const street = document.querySelector("#street");
const addressOptions = [...street.options].slice(1);
const category = document.querySelector("#category");
const preview = document.querySelector("#department-preview");
const defaultPreview = preview.textContent;
const description = document.querySelector("#description");
const count = document.querySelector("#description-count");

function filterStreets() {
  const selectedStreet = street.value;
  const available = addressOptions.filter((option) => option.dataset.district === district.value);
  street.replaceChildren(new Option(district.value ? "Küçəni seçin" : "Əvvəl rayonu seçin", ""), ...available);
  street.disabled = !district.value;
  if (available.some((option) => option.value === selectedStreet)) {
    street.value = selectedStreet;
  }
}

function showDepartment() {
  preview.textContent = category.selectedOptions[0]?.dataset.department || defaultPreview;
}

function updateCount() {
  count.textContent = `${description.value.length} / 1000`;
}

district.addEventListener("change", filterStreets);
category.addEventListener("change", showDepartment);
description.addEventListener("input", updateCount);
count.hidden = false;
filterStreets();
showDepartment();
updateCount();
