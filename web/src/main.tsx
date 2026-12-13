import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './app/App'
import './styles/global.css'

const root = createRoot(document.getElementById('root')!)

// 只有原生窗口的入口加载桌面布局及样式，浏览器仍打开原 WebUI。
if (new URLSearchParams(window.location.search).get('desktop') === '1') {
  void import('./desktop/DesktopApp').then(({ default: DesktopApp }) => {
    root.render(<StrictMode><DesktopApp /></StrictMode>)
  })
} else {
  root.render(<StrictMode><App /></StrictMode>)
}
