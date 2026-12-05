import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// 正式版签名：密钥和密码放在仓库外（E:\AndroidDev\keystore\signing.properties），不提交到 Git。
// 文件内容：storeFile=…jks 路径  storePassword=…  keyAlias=…  keyPassword=…
val signingProps = Properties().apply {
    val f = file(System.getenv("SVTOOLBOX_SIGNING") ?: "E:/AndroidDev/keystore/signing.properties")
    if (f.isFile) f.inputStream().use { load(it) }
}

android {
    namespace = "io.github.svtoolbox"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.svtoolbox"
        minSdk = 24
        targetSdk = 36
        versionCode = 7
        versionName = "2.3.7"          // 和电脑版工具箱同一个版本号
        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    buildFeatures {
        aidl = true
        buildConfig = true
    }

    signingConfigs {
        if (signingProps.getProperty("storeFile") != null) {
            create("release") {
                storeFile = file(signingProps.getProperty("storeFile"))
                storePassword = signingProps.getProperty("storePassword")
                keyAlias = signingProps.getProperty("keyAlias")
                keyPassword = signingProps.getProperty("keyPassword")
            }
        }
    }

    // 两个 App 共用一套代码：toolbox = 影之诗工具箱；export = 影之诗数据导出（扫描并打包怀旧服等的数据）
    flavorDimensions += "app"
    productFlavors {
        create("toolbox") {
            dimension = "app"
        }
        create("export") {
            dimension = "app"
            applicationIdSuffix = ".export"
            versionNameSuffix = "-export"
        }
    }

    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }

    // 贴图编解码本地库 libsvtex.so（ASTC / ETC 等），Python 用 ctypes 调用
    ndkVersion = "29.0.14206865"
    externalNativeBuild {
        cmake {
            path = file("../native/CMakeLists.txt")
            version = "3.31.6"
        }
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true      // 本地库解压到磁盘（Python 用 ctypes 加载自编译的库要用到）
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

// 电脑版的处理代码（svwb_skinswap）原样带进 App，和 src/main/python 一起打包
val syncPcCode by tasks.registering(Sync::class) {
    from("../../svwb_skinswap") {
        include("*.py")
        include("web/**")
        include("data/classic_bg.zip")
        include("data/classic_pfx.zip")
        include("data/classic_frames.zip")
        include("data/wb_fx.zip")
        include("data/packed_codebooks_aoTuV_603.bin")
    }
    into(layout.buildDirectory.dir("pysrc/svwb_skinswap"))
}
tasks.named("preBuild") { dependsOn(syncPcCode) }
tasks.matching { it.name.endsWith("PythonSources") }.configureEach { dependsOn(syncPcCode) }

chaquopy {
    sourceSets {
        getByName("main") {
            srcDir(layout.buildDirectory.dir("pysrc"))
            srcDir("../pyvendor")          // 纯 Python 版 UnityPy（PyPI 上的新版只有带本地加速模块的包）
        }
    }
    defaultConfig {
        version = "3.13"
        extractPackages("svwb_skinswap")    // server.py 按文件路径读 web/ 下的网页，要解压到磁盘
        buildPython("E:/AndroidDev/python313/python.exe")
        pip {
            // 不让 pip 自动装依赖：UnityPy 依赖的几个贴图本地库没有安卓版，由 src/main/python 里的兼容模块代替
            options("--no-deps")
            install("attrs")
            install("fsspec")
            install("brotli")
            install("lz4")
            install("pillow")
            install("numpy")
            install("chaquopy-openblas")    // numpy 的本地依赖（--no-deps 不会自动装；缺了手机上一导入 numpy 就报
            install("chaquopy-libcxx")      // 「_multiarray_umath.so … namespace clns-…」，一代主战者全部失败）
            install("chaquopy-libjpeg")     // pillow 的本地依赖（加了 --no-deps 要手动列出）
            install("chaquopy-freetype")
        }
    }
}

dependencies {
    implementation("dev.rikka.shizuku:api:13.1.5")
    implementation("dev.rikka.shizuku:provider:13.1.5")
}
