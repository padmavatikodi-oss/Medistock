# MediStock: Cloud-Based Medical Inventory Management & Automated Stock Monitoring

MediStock is a Python and Flask web application designed for hospitals and healthcare facilities to track medicine inventory, batch numbers, expiry dates, and stock thresholds in real time, with automated low-stock email notifications via Amazon SNS and persistent cloud storage on Amazon DynamoDB.

## Architecture Overview

- **Application Tier:** Python 3, Flask, Gunicorn hosted on **Amazon EC2**
- **Database Tier:** **Amazon DynamoDB** (`medistock_users`, `medistock_medicines`, `medistock_alerts`), with a built-in **Local JSON Store** mode (`STORAGE_MODE=local`) for immediate offline testing without AWS credentials
- **Security & Access Control:** **AWS IAM** instance role for EC2-to-DynamoDB/SNS access, Werkzeug password hashing, HTTP-only Flask sessions, and 3-tier RBAC (`admin`, `pharmacist`, `staff`)
- **Automated Notifications:** **Amazon SNS** email alerts triggered whenever medicine quantities fall below their defined thresholds

## Quick Start (Local Mode — No AWS Required)

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Run the automated test suite:
   ```bash
   python -m unittest discover -s tests -v
   ```
3. Start the Flask application:
   ```bash
   python app.py
   ```
4. Open `http://127.0.0.1:5000` in your browser, register the first user (defaults to `admin`), and optionally click **Load Sample Data** on the dashboard.

## AWS Deployment (EC2 + DynamoDB + IAM + SNS)

### 1. Create an IAM Role for EC2
Attach an IAM policy granting least-privilege access to your MediStock DynamoDB tables and SNS topic:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Scan",
        "dynamodb:CreateTable",
        "dynamodb:DescribeTable",
        "dynamodb:ListTables"
      ],
      "Resource": "arn:aws:dynamodb:*:*:table/medistock_*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "sns:Publish",
        "sns:CreateTopic",
        "sns:Subscribe"
      ],
      "Resource": "arn:aws:sns:*:*:medistock-*"
    }
  ]
}
```

### 2. Provision DynamoDB Tables & SNS Topic
On your EC2 instance (or locally with configured AWS CLI credentials):
```bash
python aws_setup.py --region us-east-1 --sns-email pharmacy-alerts@example.com
```
Confirm the subscription link sent to your email by Amazon SNS.

### 3. Configure `.env`
Copy `.env.example` to `.env` and update values:
```env
SECRET_KEY=<generate-a-long-random-secret>
STORAGE_MODE=aws
AWS_REGION=us-east-1
SNS_ENABLED=true
SNS_TOPIC_ARN=arn:aws:sns:us-east-1:123456789012:medistock-low-stock-alerts
```

### 4. Run on Amazon EC2 with Gunicorn
```bash
gunicorn --workers 2 --bind 0.0.0.0:5000 app:app
```
Ensure your EC2 Security Group allows inbound TCP traffic on port `5000` (or `80`/`443` behind Nginx or an Application Load Balancer). Use `/health` as the load balancer health check path.

## Role Permissions Summary

| Role | View Dashboard & Alerts | Add / Edit / Adjust Stock | Scan & Trigger Alerts | Delete Medicines | Manage Users |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **staff** | Yes | No | No | No | No |
| **pharmacist** | Yes | Yes | Yes | No | No |
| **admin** | Yes | Yes | Yes | Yes | Yes |
