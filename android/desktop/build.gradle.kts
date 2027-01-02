import org.gradle.jvm.application.tasks.CreateStartScripts
import org.jetbrains.compose.desktop.application.dsl.TargetFormat
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.compose")
    id("org.jetbrains.kotlin.plugin.compose")
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    implementation(project(":shared"))
    implementation(compose.desktop.currentOs)
    implementation(compose.material3)
    implementation("org.json:json:20250517")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.10.2")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-swing:1.10.2")
    testImplementation(kotlin("test"))
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
}

// Prebuilt JVM distribution used by scripts/cointos-hub-desktop to skip Gradle on launch.
val desktopStartScripts = tasks.register<CreateStartScripts>("desktopStartScripts") {
    applicationName = "desktop"
    mainClass.set("org.cointos.hub.desktop.MainKt")
    outputDir = layout.buildDirectory.dir("desktop-scripts").get().asFile
    classpath = files(tasks.named("jar"), configurations.runtimeClasspath)
}

tasks.register<Sync>("installDist") {
    dependsOn(desktopStartScripts)
    into(layout.buildDirectory.dir("install/desktop"))
    from(desktopStartScripts) { into("bin") }
    from(tasks.named("jar")) { into("lib") }
    from(configurations.runtimeClasspath) { into("lib") }
}

compose.desktop {
    application {
        mainClass = "org.cointos.hub.desktop.MainKt"
        nativeDistributions {
            targetFormats(TargetFormat.Deb, TargetFormat.AppImage)
            packageName = "CointOS Hub"
            packageVersion = "0.69.0"
        }
    }
}
