// ===== Chatbot widget =====
document.addEventListener('DOMContentLoaded', ()=>{
  const fab = document.getElementById('chatFab');
  const panel = document.getElementById('chatPanel');
  const form = document.getElementById('chatForm');
  const input = document.getElementById('chatInput');
  const body = document.getElementById('chatBody');

  // The round button and the "Need help?" label both open the chat
  [fab, document.getElementById('chatLabel')].forEach(btn=>{
    if(!btn) return;
    btn.addEventListener('click', ()=>{
      panel.classList.toggle('open');
      if(panel.classList.contains('open')) input.focus();
    });
  });

  if(form){
    form.addEventListener('submit', async (e)=>{
      e.preventDefault();
      const text = input.value.trim();
      if(!text) return;

      appendMsg(text, 'user');
      input.value = '';

      const thinkingMsg = appendMsg('...', 'bot');

      try{
        const res = await fetch('/chatbot/ask/', {
          method: 'POST',
          headers: {'Content-Type':'application/json', 'X-CSRFToken': getCookie('csrftoken')},
          body: JSON.stringify({message: text})
        });
        const data = await res.json();
        thinkingMsg.textContent = data.reply;
      }catch(err){
        thinkingMsg.textContent = "Sorry, I couldn't reach the AI assistant. Please try again.";
      }
    });
  }

  function appendMsg(text, who){
    const div = document.createElement('div');
    div.className = `chat-msg ${who}`;
    div.textContent = text;
    body.appendChild(div);
    body.scrollTop = body.scrollHeight;
    return div;
  }
});

function getCookie(name){
  const value = `; ${document.cookie}`;
  const parts = value.split(`; ${name}=`);
  if(parts.length === 2) return parts.pop().split(';').shift();
}


// ===== Show / hide password (login + register) =====
document.querySelectorAll('[data-toggle-password]').forEach(btn=>{
  btn.addEventListener('click', ()=>{
    const field = document.getElementById(btn.dataset.togglePassword);
    const show = field.type === 'password';
    field.type = show ? 'text' : 'password';
    btn.textContent = show ? 'Hide' : 'Show';
    btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    btn.setAttribute('aria-pressed', show);
  });
});


// ===== "+ Cart" on the home page and the menu: add without reloading =====
// Listens on the whole page, so it also works for dishes loaded later.
// If anything fails, the form is sent the normal way instead.
document.addEventListener('submit', async (e)=>{
  const form = e.target;
  if(!form.matches('form[data-add-to-cart]')) return;
  e.preventDefault();
  const btn = form.querySelector('button');
  btn.disabled = true;
  try{
    const res = await fetch(form.action, {
      method: 'POST',
      headers: {'X-Requested-With': 'XMLHttpRequest'},
      body: new FormData(form)
    });
    if(!res.ok) throw new Error(res.status);
    const data = await res.json();
    document.getElementById('cartCount').textContent = data.cart_count;
    btn.textContent = 'Added ✓';
    setTimeout(()=>{ btn.textContent = '+ Cart'; }, 1500);
  }catch(err){
    form.submit();
  }finally{
    btn.disabled = false;
  }
});
