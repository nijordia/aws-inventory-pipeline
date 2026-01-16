"""
AWS Inventory Alert Lambda Function

This Lambda function is triggered when a CSV file is uploaded to the configured
S3 bucket. It parses the inventory data, identifies products with stock levels
below their minimum threshold, and sends an SNS notification if any are found.

Expected CSV format:
    product,current_stock,min_stock
    Widget A,50,20
    Widget B,5,10

Environment Variables:
    SNS_TOPIC_ARN: ARN of the SNS topic for sending alerts

Author: nijordia (https://github.com/nijordia)
"""

import json
import csv
import os
import boto3
from io import StringIO
from urllib.parse import unquote_plus

# Initialize AWS clients outside handler for connection reuse
s3_client = boto3.client('s3')
sns_client = boto3.client('sns')


def lambda_handler(event, context):
    """
    Main Lambda handler triggered by S3 upload events.

    Args:
        event: S3 event notification containing bucket and object details
        context: Lambda context object

    Returns:
        dict: Response with statusCode and body message
    """
    print(f"Received event: {json.dumps(event)}")

    # Get SNS topic ARN from environment
    sns_topic_arn = os.environ.get('SNS_TOPIC_ARN')
    if not sns_topic_arn:
        raise ValueError("SNS_TOPIC_ARN environment variable not set")

    try:
        # Extract bucket and key from S3 event
        record = event['Records'][0]
        bucket = record['s3']['bucket']['name']
        key = unquote_plus(record['s3']['object']['key'])

        print(f"Processing file: s3://{bucket}/{key}")

        # Skip non-CSV files
        if not key.lower().endswith('.csv'):
            print(f"Skipping non-CSV file: {key}")
            return {
                'statusCode': 200,
                'body': 'Skipped non-CSV file'
            }

        # Download and read CSV from S3
        csv_content = download_csv_from_s3(bucket, key)

        # Parse CSV and find low stock items
        low_stock_items = parse_inventory_csv(csv_content)

        print(f"Found {len(low_stock_items)} low stock items")

        # Send alert if low stock items found
        if low_stock_items:
            send_alert(sns_topic_arn, low_stock_items, key)
            return {
                'statusCode': 200,
                'body': f'Alert sent for {len(low_stock_items)} low stock items'
            }
        else:
            print("All stock levels OK - no alert needed")
            return {
                'statusCode': 200,
                'body': 'All stock levels OK'
            }

    except KeyError as e:
        error_msg = f"Invalid event structure: {str(e)}"
        print(f"Error: {error_msg}")
        raise ValueError(error_msg)
    except Exception as e:
        print(f"Error processing inventory: {str(e)}")
        raise


def download_csv_from_s3(bucket: str, key: str) -> str:
    """
    Download and decode CSV content from S3.

    Args:
        bucket: S3 bucket name
        key: S3 object key

    Returns:
        str: Decoded CSV content
    """
    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
        return response['Body'].read().decode('utf-8')
    except s3_client.exceptions.NoSuchKey:
        raise FileNotFoundError(f"File not found: s3://{bucket}/{key}")
    except Exception as e:
        raise RuntimeError(f"Error downloading from S3: {str(e)}")


def parse_inventory_csv(csv_content: str) -> list:
    """
    Parse CSV content and identify low stock items.

    Args:
        csv_content: Raw CSV string content

    Returns:
        list: List of dictionaries containing low stock item details
    """
    low_stock_items = []
    reader = csv.DictReader(StringIO(csv_content))

    # Validate required columns exist
    required_columns = {'product', 'current_stock', 'min_stock'}
    if reader.fieldnames is None:
        raise ValueError("CSV file is empty or has no headers")

    actual_columns = set(col.lower().strip() for col in reader.fieldnames)
    missing_columns = required_columns - actual_columns

    if missing_columns:
        raise ValueError(
            f"CSV missing required columns: {missing_columns}. "
            f"Found columns: {reader.fieldnames}"
        )

    # Create column name mapping (case-insensitive)
    column_map = {col.lower().strip(): col for col in reader.fieldnames}

    for row_num, row in enumerate(reader, start=2):
        try:
            # Get values using case-insensitive column mapping
            product = row[column_map.get('product', 'product')].strip()
            current_stock = int(row[column_map.get('current_stock', 'current_stock')])
            min_stock = int(row[column_map.get('min_stock', 'min_stock')])

            # Skip empty product names
            if not product:
                print(f"Warning: Skipping row {row_num} with empty product name")
                continue

            # Check if current stock is below minimum
            if current_stock < min_stock:
                low_stock_items.append({
                    'product': product,
                    'current_stock': current_stock,
                    'min_stock': min_stock,
                    'shortage': min_stock - current_stock
                })

        except ValueError as e:
            print(f"Warning: Skipping row {row_num} - invalid number format: {e}")
            continue
        except KeyError as e:
            print(f"Warning: Skipping row {row_num} - missing column: {e}")
            continue

    return low_stock_items


def send_alert(topic_arn: str, low_stock_items: list, filename: str) -> None:
    """
    Send SNS alert with low stock information.

    Args:
        topic_arn: SNS topic ARN
        low_stock_items: List of low stock item dictionaries
        filename: Source filename for reference
    """
    message = format_alert_message(low_stock_items, filename)

    try:
        response = sns_client.publish(
            TopicArn=topic_arn,
            Subject='⚠️ Low Stock Alert - Immediate Attention Required',
            Message=message
        )
        print(f"Alert published successfully. MessageId: {response['MessageId']}")
    except Exception as e:
        raise RuntimeError(f"Failed to publish SNS alert: {str(e)}")


def format_alert_message(low_stock_items: list, filename: str) -> str:
    """
    Format a human-readable alert message.

    Args:
        low_stock_items: List of low stock item dictionaries
        filename: Source filename for reference

    Returns:
        str: Formatted alert message
    """
    message_lines = [
        "LOW STOCK ALERT",
        "=" * 50,
        f"Source File: {filename}",
        f"Items Below Minimum Stock: {len(low_stock_items)}",
        "",
        "ITEMS REQUIRING ATTENTION:",
        "-" * 50,
    ]

    # Sort by shortage amount (most critical first)
    sorted_items = sorted(low_stock_items, key=lambda x: x['shortage'], reverse=True)

    for item in sorted_items:
        message_lines.append(
            f"• {item['product']}\n"
            f"  Current Stock: {item['current_stock']}\n"
            f"  Minimum Stock: {item['min_stock']}\n"
            f"  Shortage: {item['shortage']} units\n"
        )

    message_lines.extend([
        "-" * 50,
        "Please restock these items as soon as possible.",
        "",
        "This is an automated alert from AWS Inventory Alert Pipeline."
    ])

    return "\n".join(message_lines)


# For local testing
if __name__ == "__main__":
    # Sample test event
    test_event = {
        "Records": [
            {
                "s3": {
                    "bucket": {"name": "test-bucket"},
                    "object": {"key": "test-inventory.csv"}
                }
            }
        ]
    }

    # Mock CSV content for testing
    test_csv = """product,current_stock,min_stock
Widget A,50,20
Widget B,5,10
Gadget X,100,25
Gadget Y,3,15
Sensor Z,0,5"""

    # Test parsing function
    low_stock = parse_inventory_csv(test_csv)
    print("Low stock items found:")
    for item in low_stock:
        print(f"  - {item['product']}: {item['current_stock']}/{item['min_stock']}")

    # Test message formatting
    if low_stock:
        print("\nFormatted Alert Message:")
        print(format_alert_message(low_stock, "test-inventory.csv"))
