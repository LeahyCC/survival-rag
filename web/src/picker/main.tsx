import { StrictMode } from 'react'

import { createRoot } from 'react-dom/client'

import { PickerApp } from './PickerApp'

import '../index.css'
import './picker.css'

const root = document.getElementById('root')
if (!root) throw new Error('picker.html is missing <div id="root">')

createRoot(root).render(
  <StrictMode>
    <PickerApp />
  </StrictMode>,
)
