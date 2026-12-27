import { UIAbility } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';

export default class EntryAbility extends UIAbility {
  async onWindowStageCreate(stage: window.WindowStage): Promise<void> {
    try {
      await stage.loadContent('pages/Index');
    } catch {
      console.error('Cutleaf: cannot load editor');
      return;
    }
    try {
      const screen = stage.getMainWindowSync();
      screen.setWindowBackgroundColor('#101214');
      await screen.setWindowSystemBarProperties({
        statusBarColor: '#101214', statusBarContentColor: '#FFFFFF',
        navigationBarColor: '#101214', navigationBarContentColor: '#FFFFFF'
      });
    } catch {
      console.warn('Cutleaf: window style unavailable');
    }
  }
}
