package com.hyunwookshin.nudge

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.ColorFilter
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.drawable.Drawable
import android.util.LruCache
import android.view.View
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.URL
import kotlin.math.max

/**
 * Project pictures: licensed images in the public S3 bucket (names come from the server, see
 * models/project_images.py). Loaded once and kept in a small in-memory cache.
 */
object ProjectPictures {
    private const val BASE = "https://nudge-project-cards.s3.us-east-2.amazonaws.com/project-cards"

    fun url(name: String, thumb: Boolean = false): String =
        "$BASE/${if (thumb) "thumb" else "full"}/${android.net.Uri.encode(name)}.jpg"

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val cache = object : LruCache<String, Bitmap>(24 * 1024 * 1024) {   // ~24 MB of pixels
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }

    /**
     * Loads [url] and hands the bitmap to [onLoaded] on the main thread, unless [owner] (a recycled
     * list row) was meanwhile bound to something else: the owner's tag must still equal [url].
     */
    fun load(url: String, owner: View, onLoaded: (Bitmap) -> Unit) {
        owner.setTag(R.id.picture_url_tag, url)
        cache.get(url)?.let { onLoaded(it); return }
        scope.launch {
            val bitmap = withContext(Dispatchers.IO) {
                runCatching { URL(url).openStream().use { BitmapFactory.decodeStream(it) } }.getOrNull()
            } ?: return@launch
            cache.put(url, bitmap)
            if (owner.getTag(R.id.picture_url_tag) == url) onLoaded(bitmap)
        }
    }

    fun forget(owner: View) = owner.setTag(R.id.picture_url_tag, null)
}

/** A picture scaled to cover its bounds (cropping the overflow), under a translucent veil. */
class CoverDrawable(private val bitmap: Bitmap, private val veil: Int) : Drawable() {
    private val paint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
    private val veilPaint = Paint().apply { color = veil }
    private val matrix = Matrix()

    override fun draw(canvas: Canvas) {
        val b = bounds
        if (b.isEmpty) return
        val scale = max(b.width() / bitmap.width.toFloat(), b.height() / bitmap.height.toFloat())
        matrix.reset()
        matrix.postScale(scale, scale)
        matrix.postTranslate(b.left + (b.width() - bitmap.width * scale) / 2f, b.top + (b.height() - bitmap.height * scale) / 2f)
        canvas.save()
        canvas.clipRect(b)
        canvas.drawBitmap(bitmap, matrix, paint)
        canvas.restore()
        canvas.drawRect(b, veilPaint)
    }

    override fun setAlpha(alpha: Int) { paint.alpha = alpha }
    override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter }
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}
