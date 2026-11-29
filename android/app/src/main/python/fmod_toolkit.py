"""手机版的 fmod_toolkit 空壳：UnityPy 导入时会加载音频导出模块，但工具从不导出 AudioClip。"""


def raw_to_wav(*args, **kwargs):
    raise NotImplementedError('手机版不支持导出 Unity 音频（工具用不到）')
