import React from 'react';
import {resetPreferences} from './preferences.mjs';
import {workbenchLayout} from './workbench.mjs';

export class AppBoundary extends React.Component {
  state = {failed: false};
  static getDerivedStateFromError() { return {failed: true}; }
  async resetLayout() {
    this.setState({resetting:true,error:''});
    try {
      const bootstrap=await fetch('/api/bootstrap');
      if(!bootstrap.ok)throw Error();
      const {token,workbench_settings:settings}=await bootstrap.json();
      if(settings?.layout){
        const saved=await fetch('/api/workbench-layout',{method:'PUT',headers:{'Content-Type':'application/json','X-App-Token':token},
          body:JSON.stringify({revision:settings.revision,layout:workbenchLayout(null)})});
        if(!saved.ok||!(await saved.json()).saved)throw Error();
      }
      resetPreferences();
      location.reload();
    }catch{this.setState({resetting:false,error:'暂时无法重置工作台布局，请重试'});}
  }
  render() {
    if (!this.state.failed) return this.props.children;
    return <main className="app-recovery" role="alert">
      <h1>页面遇到错误</h1>
      <p>后台采集独立于页面运行。可以重载页面，或清除本机显示偏好后重试；统计数据和登录资料会保留。</p>
      <button onClick={() => location.reload()}>重载页面</button>{' '}
      <button disabled={this.state.resetting} onClick={() => this.resetLayout()}>重置显示偏好并重载</button>
      {this.state.error&&<p role="status">{this.state.error}</p>}
    </main>;
  }
}
