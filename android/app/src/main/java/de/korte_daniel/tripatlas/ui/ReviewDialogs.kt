package de.korte_daniel.tripatlas.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import de.korte_daniel.tripatlas.R
import de.korte_daniel.tripatlas.ReviewPrompt

private val reasons = listOf(
    "bug" to R.string.review_reason_bug, "missing" to R.string.review_reason_missing,
    "complicated" to R.string.review_reason_complicated, "other" to R.string.review_reason_other,
)

/** The prompt for a Play Store rating and the form "What bothers you?", in the look of the web interface (card, pills). */
@Composable
fun ReviewDialogs(prompt: ReviewPrompt) {
    when (prompt.view) {
        ReviewPrompt.View.CLOSED -> {}
        ReviewPrompt.View.ASK -> Card("review_ask", prompt::later) { Ask(prompt) }
        ReviewPrompt.View.FEEDBACK -> Card("review_feedback", prompt::back) { Feedback(prompt) }
    }
}

@Composable
private fun Card(tag: String, dismiss: () -> Unit, content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    Dialog(onDismissRequest = dismiss) {
        // --surface and --border of web/src/app.css
        Surface(
            shape = RoundedCornerShape(14.dp), color = if (dark) Color(0xFF161B22) else Color.White,
            contentColor = MaterialTheme.colorScheme.onSurface, shadowElevation = 8.dp,
            border = BorderStroke(1.dp, if (dark) Color(0xFF2B333D) else Color(0xFFE2E5EA)),
            modifier = Modifier.fillMaxWidth().imePadding().testTag(tag),
        ) {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(22.dp), verticalArrangement = Arrangement.spacedBy(20.dp)) { content() }
        }
    }
}

@Composable
private fun Ask(prompt: ReviewPrompt) {
    val c = MaterialTheme.colorScheme
    Box(Modifier.size(48.dp).clip(CircleShape).background(c.primary.copy(alpha = 0.12f)), contentAlignment = Alignment.Center) {
        Star(c.primary, Modifier.size(26.dp))
    }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(stringResource(R.string.review_title), fontSize = 22.sp, lineHeight = 28.sp, fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.review_text), fontSize = 15.sp, lineHeight = 22.sp, color = c.onSurfaceVariant)
    }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Pill(stringResource(R.string.review_rate), c.primary, c.onPrimary, "review_rate", onClick = prompt::rate)
        Pill(stringResource(R.string.review_bothers), Color.Transparent, c.primary, "review_bothers", border = c.primary, onClick = prompt::somethingBothersMe)
        Pill(stringResource(R.string.review_later), Color.Transparent, c.onSurfaceVariant, "review_later", height = 44.dp, onClick = prompt::later)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Feedback(prompt: ReviewPrompt) {
    val c = MaterialTheme.colorScheme
    var reason by rememberSaveable { mutableStateOf("") }
    var text by rememberSaveable { mutableStateOf("") }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(stringResource(R.string.review_feedback_title), fontSize = 22.sp, lineHeight = 28.sp, fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.review_feedback_text), fontSize = 15.sp, lineHeight = 22.sp, color = c.onSurfaceVariant)
    }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        reasons.forEach { (id, name) ->
            val on = reason == id
            Box(
                Modifier.heightIn(min = 44.dp).clip(CircleShape).background(if (on) c.primary else Color.Transparent)
                    .border(1.dp, if (on) c.primary else c.onSurfaceVariant, CircleShape)
                    .clickable { reason = if (on) "" else id }.semantics { role = Role.Checkbox; selected = on }
                    .padding(horizontal = 16.dp).testTag("review_reason_$id"),
                contentAlignment = Alignment.Center,
            ) { Text(stringResource(name), fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = if (on) c.onPrimary else c.onSurface) }
        }
    }
    OutlinedTextField(
        text, { text = it }, label = { Text(stringResource(R.string.review_message)) },
        placeholder = { Text(stringResource(R.string.review_message_hint)) }, minLines = 4, maxLines = 8, shape = RoundedCornerShape(9.dp),
        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
        modifier = Modifier.fillMaxWidth().testTag("review_text"),
    )
    if (prompt.noMailApp) Text(stringResource(R.string.review_no_mail_app, prompt.email), fontSize = 13.sp, lineHeight = 19.sp, color = c.error,
        modifier = Modifier.testTag("review_no_mail_app"))
    else Text(stringResource(R.string.review_note), fontSize = 13.sp, lineHeight = 19.sp, color = c.onSurfaceVariant)
    val chosen = reasons.firstOrNull { it.first == reason }?.let { stringResource(it.second) }
    val ready = reason.isNotEmpty() || text.isNotBlank()
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Pill(stringResource(R.string.review_open_mail), c.primary, c.onPrimary, "review_open_mail", enabled = ready) { prompt.openMail(chosen, text) }
        Pill(stringResource(R.string.cancel), Color.Transparent, c.onSurfaceVariant, "review_cancel", height = 44.dp, onClick = prompt::back)
    }
}

/** A full-width pill button. */
@Composable
private fun Pill(text: String, background: Color, content: Color, tag: String, height: Dp = 48.dp, border: Color? = null,
                 enabled: Boolean = true, onClick: () -> Unit) {
    val c = MaterialTheme.colorScheme
    Surface(
        shape = CircleShape, color = if (enabled) background else c.onSurface.copy(alpha = 0.12f),
        contentColor = if (enabled) content else c.onSurface.copy(alpha = 0.5f), border = border?.let { BorderStroke(1.dp, it) },
        modifier = Modifier.fillMaxWidth().height(height).clip(CircleShape).clickable(enabled = enabled, role = Role.Button, onClick = onClick).testTag(tag),
    ) {
        Box(Modifier.padding(horizontal = 16.dp), contentAlignment = Alignment.Center) {
            Text(text, fontSize = 15.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, maxLines = 2)
        }
    }
}

/** The star as an outline (24 grid). */
@Composable
private fun Star(color: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        val f = size.minDimension / 24f
        val points = listOf(12f to 3.5f, 14.6f to 8.8f, 20.5f to 9.7f, 16.3f to 13.8f, 17.3f to 19.6f, 12f to 16.8f, 6.7f to 19.6f, 7.7f to 13.8f, 3.5f to 9.7f, 9.4f to 8.8f)
        val path = Path().apply {
            points.forEachIndexed { i, (x, y) -> if (i == 0) moveTo(x * f, y * f) else lineTo(x * f, y * f) }
            close()
        }
        drawPath(path, color, style = Stroke(width = 1.8f * f, join = StrokeJoin.Round))
    }
}
