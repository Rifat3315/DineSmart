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
    // 401: not logged in. The dish is remembered and added after the login.
    if(res.status === 401){
      window.location = (await res.json()).login_url;
      return;
    }
    // 409: not added, e.g. no more left in stock
    if(!res.ok && res.status !== 409) throw new Error(res.status);
    const data = await res.json();
    document.getElementById('cartCount').textContent = data.cart_count;
    if(data.error){
      showNote(data.error);
    }else{
      btn.textContent = 'Added ✓';
      setTimeout(()=>{ btn.textContent = '+ Cart'; }, 1500);
    }
  }catch(err){
    form.submit();
  }finally{
    btn.disabled = form.closest('.dish-card')?.classList.contains('is-sold-out') || false;
  }
});

// A short message at the bottom of the screen
function showNote(text){
  const note = document.createElement('div');
  note.className = 'cart-note';
  note.setAttribute('role', 'status');
  note.textContent = text;
  document.body.append(note);
  setTimeout(()=>note.remove(), 3000);
}


// ===== Stock on dish cards: ask the server again every few seconds =====
// So when the staff change the stock, an open menu page shows it without a reload.
if(document.querySelector('[data-dish]')){
  const seconds = Number(document.body.dataset.stockRefresh) || 30;
  setInterval(async ()=>{
    let stock;
    try{
      const res = await fetch(document.body.dataset.stockUrl);
      if(!res.ok) return;
      stock = await res.json();
    }catch(err){ return; }
    // Looked up each time: the menu page replaces its cards when you search
    document.querySelectorAll('[data-dish]').forEach(card=>{
      const dish = stock[card.dataset.dish];
      if(!dish) return;
      const soldOut = !dish.available;
      card.classList.toggle('is-sold-out', soldOut);
      card.querySelector('.sold-out-tag').hidden = !soldOut;
      const left = card.querySelector('.stock-left');
      left.hidden = soldOut || dish.stock === null;
      if(dish.stock !== null) left.textContent = `Only ${dish.stock} left`;
      const btn = card.querySelector('form[data-add-to-cart] button');
      btn.disabled = soldOut;
      if(!btn.textContent.includes('✓')) btn.textContent = soldOut ? 'Sold out' : '+ Cart';
    });
  }, seconds * 1000);
}
