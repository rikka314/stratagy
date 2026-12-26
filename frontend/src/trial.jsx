import { createRoot } from 'react-dom/client'
import { useState } from 'react'
import './styles.css'
import { Lab } from './pages/LabPage'

function Trial(){
  const [zh,set]=useState(true)
  return <><button className="switch-language" onClick={()=>{document.documentElement.lang=zh?'en':'zh-CN';set(!zh)}}>{zh?'English':'中文'}</button>
  <Lab data={window.trialData} zh={zh} offline/></>
}
createRoot(document.getElementById('root')).render(<Trial/>)

