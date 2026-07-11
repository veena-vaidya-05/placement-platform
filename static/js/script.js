// Shared, lightweight interactions. Page-specific logic lives in each template's
// {% block scripts %} so every page only loads what it needs.

document.querySelectorAll('.flash').forEach(el => {
    setTimeout(() => { el.style.opacity = '0'; }, 4000);
});
