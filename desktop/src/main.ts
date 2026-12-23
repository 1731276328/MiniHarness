import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { trackImeComposition } from './lib/ime'
import './styles/tokens.css'

const stopImeTracking = trackImeComposition(document)
import.meta.hot?.dispose(stopImeTracking)

const app = createApp(App)
app.use(createPinia())
app.mount('#app')
