package fr.nicolaslaval.deviceagent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.hardware.HardwareBuffer
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.DisplayMetrics
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import java.io.ByteArrayOutputStream
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine

/**
 * Capture d'ecran reelle via MediaProjection.
 *
 * ORDRE IMPOSE PAR ANDROID (verifie via la doc officielle Google, source
 * developer.android.com/develop/background-work/services/fgs/service-types) :
 * 1. startForeground() avec le type mediaProjection EN PREMIER, des le debut
 *    de onStartCommand — sous 10s sous peine de ForegroundServiceDidNotStartInTimeException
 *    (un RemoteServiceException systeme, pas une exception Kotlin classique,
 *    d'ou son invisibilite dans notre rapporteur de crash applicatif).
 * 2. getMediaProjection() SEULEMENT APRES — pas l'inverse (contrairement a
 *    une version precedente de ce fichier, corrigee sur la base d'un
 *    raisonnement qui s'est revele faux a la verification).
 */
class ScreenCaptureService : Service() {

    companion object {
        private const val CHANNEL_ID = "device_agent_screencap"
        private const val NOTIF_ID = 2
        const val EXTRA_RESULT_CODE = "result_code"
        const val EXTRA_RESULT_DATA = "result_data"

        var instance: ScreenCaptureService? = null
            private set

        fun start(context: Context, resultCode: Int, resultData: Intent) {
            val intent = Intent(context, ScreenCaptureService::class.java).apply {
                putExtra(EXTRA_RESULT_CODE, resultCode)
                putExtra(EXTRA_RESULT_DATA, resultData)
            }
            androidx.core.content.ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, ScreenCaptureService::class.java))
        }
    }

    private var mediaProjection: MediaProjection? = null
    @Suppress("DEPRECATION")
    private var wakeLock: PowerManager.WakeLock? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var imageReader: ImageReader? = null

    // Android n'envoie une image que lorsque l'ecran change : sans nouvelle image, la
    // derniere est encore exacte. En memoire seulement, effacee avec le service.
    private var lastJpeg: ByteArray? = null

    private val projectionCallback = object : MediaProjection.Callback() {
        override fun onStop() {
            virtualDisplay?.release()
            imageReader?.close()
            mediaProjection = null
            stopSelf()
        }
    }

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // 1. startForeground D'ABORD, avant tout appel a MediaProjectionManager —
        // ordre confirme par la doc officielle Android, imperatif sous 10s.
        if (Build.VERSION.SDK_INT >= 34) {
            ServiceCompat.startForeground(
                this, NOTIF_ID, buildNotification(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            )
        } else {
            startForeground(NOTIF_ID, buildNotification())
        }

        if (mediaProjection != null) {
            instance = this
            return START_STICKY
        }

        val resultCode = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        val resultData = if (Build.VERSION.SDK_INT >= 33) {
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        }

        if (resultData == null) {
            stopSelf()
            return START_NOT_STICKY
        }

        // 2. getMediaProjection() APRES avoir declare le service foreground.
        val manager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val projection = manager.getMediaProjection(resultCode, resultData)
        if (projection == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        mediaProjection = projection
        projection.registerCallback(projectionCallback, Handler(Looper.getMainLooper()))

        // 3. Puis la surface de capture.
        setUpVirtualDisplay(projection)

        // Empeche l'ecran de s'eteindre tant que la capture est armee — sans ca,
        // le rendu se fige et le service peut etre tue par le systeme en arriere-plan,
        // ce qui obligeait a se reconnecter frequemment. Duree de securite (30 min) au
        // cas ou onDestroy ne serait jamais appele proprement.
        @Suppress("DEPRECATION")
        run {
            val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = powerManager.newWakeLock(
                PowerManager.SCREEN_DIM_WAKE_LOCK or PowerManager.ON_AFTER_RELEASE,
                "DeviceAgent:ScreenCaptureWakeLock"
            ).apply { acquire(30 * 60 * 1000L) }
        }

        instance = this
        return START_STICKY
    }

    private fun setUpVirtualDisplay(projection: MediaProjection) {
        val metrics = DisplayMetrics()
        val displayManager = getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val display = displayManager.getDisplay(android.view.Display.DEFAULT_DISPLAY)
        @Suppress("DEPRECATION")
        display.getRealMetrics(metrics)

        val width = metrics.widthPixels
        val height = metrics.heightPixels
        val density = metrics.densityDpi

        // Sans indicateurs d'usage, certains MIUI recents n'ecrivent jamais dans la surface.
        val reader = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ImageReader.newInstance(
                width, height, PixelFormat.RGBA_8888, 2,
                HardwareBuffer.USAGE_CPU_READ_OFTEN or HardwareBuffer.USAGE_GPU_SAMPLED_IMAGE
            )
        } else {
            ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2)
        }
        imageReader = reader

        virtualDisplay = projection.createVirtualDisplay(
            "device-agent-capture", width, height, density,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface, null, null
        )
    }

    suspend fun captureJpeg(): ByteArray? {
        val reader = imageReader ?: return null
        return suspendCancellableCoroutine { cont ->
            val image = try {
                reader.acquireLatestImage()
            } catch (e: Exception) {
                null
            }
            if (image == null) {
                if (cont.isActive) cont.resume(lastJpeg)
                return@suspendCancellableCoroutine
            }
            try {
                val plane = image.planes[0]
                val buffer = plane.buffer
                val pixelStride = plane.pixelStride
                val rowStride = plane.rowStride
                val rowPadding = rowStride - pixelStride * image.width

                val bitmap = android.graphics.Bitmap.createBitmap(
                    image.width + rowPadding / pixelStride, image.height,
                    android.graphics.Bitmap.Config.ARGB_8888
                )
                bitmap.copyPixelsFromBuffer(buffer)
                val cropped = android.graphics.Bitmap.createBitmap(bitmap, 0, 0, image.width, image.height)

                val out = ByteArrayOutputStream()
                cropped.compress(android.graphics.Bitmap.CompressFormat.JPEG, 80, out)
                lastJpeg = out.toByteArray()
                if (cont.isActive) cont.resume(lastJpeg)
            } catch (e: Exception) {
                lastJpeg = null
                if (cont.isActive) cont.resume(null)
            } finally {
                image.close()
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    @Suppress("DEPRECATION")
    override fun onDestroy() {
        wakeLock?.let { if (it.isHeld) it.release() }
        virtualDisplay?.release()
        imageReader?.close()
        mediaProjection?.unregisterCallback(projectionCallback)
        mediaProjection?.stop()
        lastJpeg = null
        if (instance === this) instance = null
        super.onDestroy()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID, "device-agent capture d'ecran", NotificationManager.IMPORTANCE_LOW
            )
            (getSystemService(NotificationManager::class.java))?.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("device-agent")
            .setContentText("Capture d'ecran active")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setOngoing(true)
            .build()
    }
}
