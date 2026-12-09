# lightgbm 本地安装说明（Windows）

## 为什么会看到这个提示

五期「机器学习分类」依赖 `lightgbm` 这个 Python 包。你的部署环境（`G:\rs_system\rs-system-optimized`）里**没有装它**，所以 ML 状态显示：

> lightgbm 未安装：请在部署环境执行 pip install lightgbm……

这是**优雅降级**设计：缺这个包时，二至四期决策树分析完全不受影响，只有五期 ML 分类不可用。系统不会因此崩溃。

> 沙箱开发环境已装好 lightgbm 4.7.0，状态接口返回 `available: true`、页面显示「LightGBM 4.7.0 就绪」——所以这是**本地环境专属**问题，不是代码 Bug。

## 最简方案：双击 run.bat（推荐，已修复）

我已在 `run.bat` 里补上了 lightgbm 自检：即使你之前装过其它依赖，现在双击 `run.bat` 也会**自动检测并在缺失时补装 lightgbm**，装完自动启动服务。

1. 关掉当前正在运行的服务窗口（黑色命令行窗口）
2. 双击 `G:\rs_system\rs-system-optimized\run.bat`
3. 首次会看到黄色提示：`[INFO] 检测到 lightgbm 未安装，正在补装…`，保持联网等它装完（约几十秒）
4. 服务启动后，浏览器访问 http://127.0.0.1:8000 ，进入「生态监测 → 五期机器学习分类」，状态应显示「LightGBM 4.7.0 就绪」

## 手动安装（run.bat 自动装失败时用）

**关键：pip 的解释器必须和 run.bat 启动服务用的是同一个。** run.bat 会依次尝试这几个 Python（`run.bat` 第 11-15 行），用`其中实际存在的那个`来装。

打开**命令提示符（cmd）**，逐条执行：

```bat
cd /d G:\rs_system\rs-system-optimized

rem ① 先确认 run.bat 实际用哪个 Python（看它启动时打印的 "Using Python: ..."）
rem    若打印的是 WorkBuddy 捆绑版，就用下面这条；否则按需选择对应解释器

rem 情况A：WorkBuddy 捆绑版 Python（run.bat 显示 Using Python: ...\.workbuddy\...\python.exe）
"C:\Users\Administrator\.workbuddy\binaries\python\versions\3.13.12\python.exe" -m pip install "lightgbm>=4.0,<5"

rem 情况B：系统 Python 3.15（run.bat 显示 Using Python: C:\Program Files\Python315\python.exe）
"C:\Program Files\Python315\python.exe" -m pip install "lightgbm>=4.0,<5"

rem 情况C：py 启动器 / PATH 里的 python
py -3 -m pip install "lightgbm>=4.0,<5"
```

只需执行与你实际情况对应的**一条**。若提示 pip 过旧，先执行 `<解释器> -m pip install --upgrade pip` 再重试。

## 验证是否装好

在 cmd 里用**同一个解释器**执行：

```bat
python -c "import lightgbm; print(lightgbm.__version__)"
```

打印出版本号（如 `4.7.0`）即成功。

## 装完必须重启服务

`lightgbm` 是**服务启动时加载**的，运行中装完不会立即生效。必须：

1. 关掉当前服务窗口（黑窗口）
2. 重新双击 `run.bat`
3. 刷新页面，五期状态应变为「LightGBM x.x.x 就绪」，提示消失

## 常见问题

- **pip install 卡住/超时**：多为网络或代理问题，可加国内镜像：
  `python -m pip install "lightgbm>=4.0,<5" -i https://pypi.tuna.tsinghua.edu.cn/simple`
- **装到了别的 Python**：这是最常见的原因。务必核对 run.bat 启动时打印的 `Using Python:` 路径，用同一个解释器的 `-m pip` 安装。
- **装完仍提示未安装**：99% 是没重启服务，或 pip 装的解释器与 run.bat 用的不是同一个。按上面两节重新核对。
- **不影响其它功能**：即使一直不装，检索下载、指数处理、时序、InSAR、矿山、生态二至四期都正常，仅五期 ML 分类不可用。
