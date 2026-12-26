const root = document.querySelector('#app')
document.title = '__APP__'
root.innerHTML = '<h1>__APP__</h1><button type="button">Start</button>'
root.querySelector('button').addEventListener('click', (event) => {
  event.currentTarget.textContent = 'Ready'
})
