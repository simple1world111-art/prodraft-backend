import boto3
import os
import json
import logging
import smtplib
import dns.resolver
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from botocore.exceptions import ClientError

# Configure logging
logger = logging.getLogger(__name__)

S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "wegpt-assets")
SQS_QUEUE_URL_IMAGE = os.getenv("SQS_QUEUE_URL_IMAGE")
SQS_QUEUE_URL_IMAGE_FAST = os.getenv("SQS_QUEUE_URL_IMAGE_FAST")
SQS_QUEUE_URL_VIDEO = os.getenv("SQS_QUEUE_URL_VIDEO")
SQS_QUEUE_URL_VIDEO_FAST = os.getenv("SQS_QUEUE_URL_VIDEO_FAST")
SQS_QUEUE_URL_V2V = os.getenv("SQS_QUEUE_URL_V2V")
SQS_QUEUE_URL_V2V_FAST = os.getenv("SQS_QUEUE_URL_V2V_FAST")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
CLOUDFRONT_DOMAIN = os.getenv("CLOUDFRONT_DOMAIN")

s3_client = boto3.client('s3', region_name=AWS_REGION)
sqs_client = boto3.client('sqs', region_name=AWS_REGION)

def get_file_url(object_name):
    """Generate the public URL for an S3 object, using CloudFront if configured"""
    if CLOUDFRONT_DOMAIN:
        return f"https://{CLOUDFRONT_DOMAIN}/{object_name}"
    return f"https://{S3_BUCKET_NAME}.s3.amazonaws.com/{object_name}"

def create_presigned_url(object_name, expiration=3600):
    """Generate a presigned URL to share an S3 object (PUT)"""
    try:
        response = s3_client.generate_presigned_url('put_object',
                                                    Params={'Bucket': S3_BUCKET_NAME,
                                                            'Key': object_name},
                                                    ExpiresIn=expiration)
    except ClientError as e:
        logger.error(f"S3 Presign Put Error: {e}")
        return None
    return response

def create_presigned_get_url(object_name, expiration=3600):
    """Generate a presigned URL to download/view an S3 object"""
    try:
        response = s3_client.generate_presigned_url('get_object',
                                                    Params={'Bucket': S3_BUCKET_NAME,
                                                            'Key': object_name},
                                                    ExpiresIn=expiration)
    except ClientError as e:
        logger.error(f"S3 Presign Get Error: {e}")
        return None
    return response

def send_email(to_email, subject, body, html=None):
    """Send email via Gmail SMTP. Returns (True, None) on success, (False, error_type) on failure.
    error_type can be: 'recipient_rejected', 'smtp_error', or 'unknown'
    """
    sender_email = os.getenv("SMTP_EMAIL", "wegptcom@gmail.com")
    sender_password = os.getenv("SMTP_PASSWORD", "").replace(" ", "")
    
    try:
        msg = MIMEMultipart('alternative')
        msg['From'] = f'WeGPT <{sender_email}>'
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))
        if html:
            msg.attach(MIMEText(html, 'html'))
        
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(sender_email, sender_password)
        text = msg.as_string()
        server.sendmail(sender_email, to_email, text)
        server.quit()
        logger.info(f"Email sent to {to_email}")
        return True
    except smtplib.SMTPRecipientsRefused as e:
        # Gmail relay rejected the recipient — email definitely invalid
        logger.error(f"SMTP Recipient Refused for {to_email}: {e}")
        return False
    except Exception as e:
        logger.error(f"SMTP Error: {e}")
        return False

def verify_email_domain(email: str) -> bool:
    """Check if the email domain has valid MX records (can receive email)."""
    try:
        domain = email.rsplit("@", 1)[-1]
        dns.resolver.resolve(domain, "MX", lifetime=5)
        return True
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN,
            dns.resolver.NoNameservers, dns.exception.Timeout, Exception):
        return False


def verify_email_mailbox(email: str) -> tuple[bool, str]:
    """
    Verify if a specific mailbox exists via SMTP RCPT TO against the
    recipient's MX server. Returns (is_valid, reason).
    
    - True, "ok"            → mailbox accepted by server
    - True, "unverifiable"  → server didn't give a clear answer (catch-all / greylisting)
    - False, reason         → mailbox rejected
    """
    try:
        domain = email.rsplit("@", 1)[-1].lower()
        
        # 1. Resolve MX records, pick highest priority (lowest preference number)
        mx_records = dns.resolver.resolve(domain, "MX", lifetime=5)
        mx_hosts = sorted(mx_records, key=lambda r: r.preference)
        if not mx_hosts:
            return False, "No MX records"
        
        mx_host = str(mx_hosts[0].exchange).rstrip(".")
        
        # 2. Connect to MX server and probe with RCPT TO
        smtp = smtplib.SMTP(timeout=10)
        smtp.connect(mx_host, 25)
        smtp.ehlo("wegpt.com")
        
        # MAIL FROM with a null sender (standard for verification)
        smtp.mail("")
        code, message = smtp.rcpt(email)
        smtp.quit()
        
        # 3. Interpret response code
        # 250 = OK (accepted), 251 = forwarding
        if code in (250, 251):
            return True, "ok"
        # 450 = temporary failure / greylisting — treat as unverifiable
        if 400 <= code < 500:
            return True, "unverifiable"
        # 550, 551, 552, 553 = mailbox doesn't exist / rejected
        if code >= 500:
            return False, f"Mailbox rejected (code {code})"
        
        return True, "unverifiable"
        
    except smtplib.SMTPServerDisconnected:
        # Server disconnected — some servers do this to block probes, treat as unverifiable
        return True, "unverifiable"
    except smtplib.SMTPConnectError:
        return True, "unverifiable"
    except (ConnectionRefusedError, OSError, TimeoutError):
        # Can't connect to MX server — don't block registration, treat as unverifiable
        return True, "unverifiable"
    except Exception as e:
        logger.warning(f"Email mailbox verification error for {email}: {e}")
        return True, "unverifiable"

def create_presigned_post(object_name, content_type=None, expiration=3600, max_size=10*1024*1024):
    """Generate a presigned URL to upload an S3 object"""
    try:
        fields = {}
        conditions = [
            ["content-length-range", 1, max_size],  # 1 byte to max_size
        ]
        
        if content_type:
            fields['Content-Type'] = content_type
            conditions.append({'Content-Type': content_type})
            
        response = s3_client.generate_presigned_post(
            Bucket=S3_BUCKET_NAME,
            Key=object_name,
            Fields=fields,
            Conditions=conditions,
            ExpiresIn=expiration
        )
    except ClientError as e:
        logger.error(f"S3 Presign Post Error: {e}")
        return None
    return response

def send_task_to_sqs(task_id, task_type, input_s3_key, user_id, is_priority=False, duration=None, start_time=None, reference_image_s3_key=None):
    """Send task details to SQS queue"""
    message_body = {
        "task_id": task_id,
        "type": task_type,
        "input_s3_key": input_s3_key,
        "user_id": user_id
    }
    if task_type.upper() == "VIDEO2VIDEO" and duration:
        message_body["duration"] = duration
    if task_type.upper() == "VIDEO2VIDEO" and start_time is not None:
        message_body["start_time"] = start_time
    if task_type.upper() == "VIDEO2VIDEO" and reference_image_s3_key:
        message_body["reference_image_s3_key"] = reference_image_s3_key
    
    # Select queue based on task type + priority
    task_upper = task_type.upper()
    if task_upper == "VIDEO2VIDEO":
        queue_url = SQS_QUEUE_URL_V2V_FAST if is_priority else SQS_QUEUE_URL_V2V
    elif task_upper == "VIDEO":
        queue_url = SQS_QUEUE_URL_VIDEO_FAST if is_priority else SQS_QUEUE_URL_VIDEO
    else:
        queue_url = SQS_QUEUE_URL_IMAGE_FAST if is_priority else SQS_QUEUE_URL_IMAGE

    if not queue_url:
        logger.error(f"Error: No queue URL configured (priority={is_priority})")
        return None

    try:
        response = sqs_client.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(message_body),
        )
        logger.info(f"Task sent to SQS: {task_id}, Type: {task_type}, Queue: {queue_url}")
    except ClientError as e:
        logger.error(f"SQS Send Error: {e}")
        return None
    return response


def download_s3_to_local(s3_key: str, local_path: str) -> str:
    """Download an S3 object to a local file path."""
    try:
        s3_client.download_file(S3_BUCKET_NAME, s3_key, local_path)
        return local_path
    except ClientError as e:
        logger.error(f"S3 Download Error: {e}")
        raise


def upload_local_to_s3(local_path: str, s3_key: str, content_type: str = "image/jpeg") -> str:
    """Upload a local file to S3 and return the S3 key."""
    try:
        s3_client.upload_file(
            local_path, S3_BUCKET_NAME, s3_key,
            ExtraArgs={"ContentType": content_type}
        )
        return s3_key
    except ClientError as e:
        logger.error(f"S3 Upload Error: {e}")
        raise


def delete_s3_object(s3_key: str) -> bool:
    """Delete an S3 object. Returns True on success, False otherwise.

    Used by the age-screening pipeline to ensure rejected images are not
    retained in storage.
    """
    if not s3_key:
        return False
    try:
        s3_client.delete_object(Bucket=S3_BUCKET_NAME, Key=s3_key)
        return True
    except ClientError as e:
        logger.error(f"S3 Delete Error for {s3_key}: {e}")
        return False


def validate_and_convert_image(s3_key: str, user_folder: str) -> tuple:
    """
    Download image from S3, validate it, and convert HEIC/HEIF to JPEG if needed.
    
    Returns: (new_s3_key, error_message)
      - If valid: (original_or_new_key, None)
      - If invalid: (None, "reason")
    """
    import tempfile
    import os as _os
    from PIL import Image

    # Register HEIC/HEIF support
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass

    tmp_path = None
    try:
        # Download from S3
        suffix = _os.path.splitext(s3_key)[-1] or '.tmp'
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp_path = tmp.name
        tmp.close()
        download_s3_to_local(s3_key, tmp_path)

        # Try opening with PIL
        img = Image.open(tmp_path)
        img.load()  # Force decode to catch truncated/corrupt images

        fmt = (img.format or '').upper()
        w, h = img.size

        # Sanity checks
        if w < 64 or h < 64:
            return None, f"Image too small ({w}x{h}). Minimum is 64x64 pixels."
        if w > 8192 or h > 8192:
            return None, f"Image too large ({w}x{h}). Maximum is 8192x8192 pixels."

        # HEIC/HEIF → JPEG conversion
        needs_conversion = fmt in ('HEIF', 'HEIC') or s3_key.lower().endswith(('.heic', '.heif'))

        # Also convert if image has alpha channel (RGBA/LA/PA) to avoid downstream issues
        if img.mode in ('RGBA', 'LA', 'PA'):
            needs_conversion = True

        if needs_conversion:
            # Convert to RGB JPEG
            if img.mode in ('RGBA', 'LA', 'PA'):
                background = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode == 'RGBA':
                    background.paste(img, mask=img.split()[3])
                else:
                    background.paste(img, mask=img.split()[-1])
                img = background
            elif img.mode != 'RGB':
                img = img.convert('RGB')

            tmp_jpg = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
            tmp_jpg_path = tmp_jpg.name
            tmp_jpg.close()
            try:
                img.save(tmp_jpg_path, format='JPEG', quality=92)

                import uuid as _uuid
                new_key = f"uploads/{user_folder}/{_uuid.uuid4().hex}_converted.jpg"
                upload_local_to_s3(tmp_jpg_path, new_key, content_type='image/jpeg')
                logger.info(f"Image converted: {s3_key} ({fmt}, {img.mode}) → {new_key}")
                return new_key, None
            finally:
                if _os.path.exists(tmp_jpg_path):
                    _os.unlink(tmp_jpg_path)

        return s3_key, None

    except Exception as e:
        error_msg = str(e)
        if 'cannot identify image file' in error_msg.lower() or 'image file is truncated' in error_msg.lower():
            return None, "The uploaded file is not a valid image or is corrupted. Please try a different image."
        logger.error(f"Image validation error for {s3_key}: {e}")
        return None, f"Image validation failed: {error_msg}"
    finally:
        if tmp_path and _os.path.exists(tmp_path):
            _os.unlink(tmp_path)
